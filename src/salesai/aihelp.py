"""右下の AI（どの画面からでも、その場で続けて話せる会話）。

- 質問・相談・案を求められたときは、読むだけで答える（ファイル・設定・DB を変えない）。
  AI ツールは読むことと Web の閲覧だけを許した形で動かす（airun の readonly）
- 作業（設定を変える・文面の型を保存する・リストを集めるなど）が要るときは、AI が何をするかを
  書いて確かめる。利用者が「この内容で実行する」を押したときだけ、同じ会話の続きで作業する
- 答えを速くするため、今の状態の写し（件数・文面の型・営業の設定）を依頼文に入れる
  （読むだけの形では、AI ツールが営業AI のコマンドを動かせないことがあるため）
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from salesai import airun, strategy
from salesai import settings as settings_mod
from salesai.clock import Clock, iso, system_clock
from salesai.errors import StateError, ValidationError

MAX_TEXT = 4000
_ACTION_RE = re.compile(r"<<<実行\s*(\{.*?\})\s*実行>>>", re.DOTALL)

ASK_RULES = (
    "あなたは営業AI の管理画面の右下にある「AI」の窓で、利用者と会話する係です。"
    "AGENTS.md の決まりを守ってください。\n"
    "今は読むだけです。ファイル・営業の設定・DB を変えず、コマンドで保存もしません。\n"
    "- 質問には、返事の中で答えてください。\n"
    "- 案（文面・件名・狙う相手など）を求められたら、案を返事に書いてください。"
    "ファイルには書きません。\n"
    "- 作業（文面の型を保存する・営業の設定を変える・リストを集める・下書きを作るなど）"
    "が要るときや、"
    "利用者が作業を頼んだときは、何をするかを1〜3行で書いて確かめ、"
    "返事の最後に次の形で書いてください。"
    "利用者が画面の「この内容で実行する」を押すと、あなたがその作業をします。\n"
    '<<<実行\n{"do": "する作業を1〜3行で"}\n実行>>>\n'
    "- 下に、今の状態の写しがあります。まずそれを使い、足りないときだけファイルを読んでください。\n"
    "- 短く、話しことばで。画面は飾りを表示しないので、マークダウンの記号（** や #、```）は使わず、"
    "見出しは「案1：」のように書いてください。"
    "承認・本番の送信・自動送信の切り替え・利用条件の同意・パスワードは扱えません。"
)
DO_RULES = (
    "利用者が、右下の「AI」の窓で、あなたが確かめた次の作業を「実行する」と決めました。"
    "その作業だけを最後まで行ってください。"
)


# ---- 会話の記録 ----------------------------------------------------------------------------


def latest_thread(conn: sqlite3.Connection) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM ai_help_threads ORDER BY id DESC LIMIT 1").fetchone()
    return dict(row) if row else None


def new_thread(conn: sqlite3.Connection, tool: str, clock: Clock = system_clock) -> dict[str, Any]:
    stamp = iso(clock())
    with conn:
        cur = conn.execute(
            "INSERT INTO ai_help_threads(tool, created_at, updated_at) VALUES (?, ?, ?)",
            (tool, stamp, stamp),
        )
    return dict(
        conn.execute("SELECT * FROM ai_help_threads WHERE id = ?", (cur.lastrowid,)).fetchone()
    )


def current_thread(
    conn: sqlite3.Connection, tool: str, clock: Clock = system_clock
) -> dict[str, Any]:
    """今の会話。AI ツールを替えたら、新しい会話にする（会話の続きは同じツールでしかできない）。"""
    t = latest_thread(conn)
    if t is None or t["tool"] != tool:
        return new_thread(conn, tool, clock)
    return t


def _add(
    conn: sqlite3.Connection,
    thread_id: int,
    role: str,
    text: str,
    *,
    screen: str = "",
    run_id: int | None = None,
    clock: Clock = system_clock,
) -> int:
    with conn:
        cur = conn.execute(
            "INSERT INTO ai_help_messages(thread_id, role, text, screen, run_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (thread_id, role, text, screen, run_id, iso(clock())),
        )
        conn.execute(
            "UPDATE ai_help_threads SET updated_at = ? WHERE id = ?", (iso(clock()), thread_id)
        )
    return int(cur.lastrowid or 0)


def messages(conn: sqlite3.Connection, thread_id: int) -> list[dict[str, Any]]:
    """会話（古い順）。作業中のものには、最後の作業の記録（run_last）を付ける。"""
    out = []
    for r in conn.execute(
        "SELECT m.*, r.status AS run_status, d.status AS done_status FROM ai_help_messages m"
        " LEFT JOIN ai_runs r ON r.id = m.run_id LEFT JOIN ai_runs d ON d.id = m.done_run_id"
        " WHERE m.thread_id = ? ORDER BY m.id",
        (thread_id,),
    ):
        d = dict(r)
        if d["run_status"] == "running" and d["run_id"]:
            last = conn.execute(
                "SELECT text FROM ai_run_events WHERE run_id = ? ORDER BY id DESC LIMIT 1",
                (d["run_id"],),
            ).fetchone()
            d["run_last"] = str(last[0]) if last else ""
        out.append(d)
    return out


def last_turn_id(conn: sqlite3.Connection, thread_id: int) -> int:
    """会話のいちばん新しい発言（あなた・AI）の番号。

    実行できるのは、これが AI の確かめのときだけ。
    """
    row = conn.execute(
        "SELECT MAX(id) FROM ai_help_messages WHERE thread_id = ? AND role IN ('user', 'ai')",
        (thread_id,),
    ).fetchone()
    return int(row[0] or 0)


def pending(conn: sqlite3.Connection, thread_id: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM ai_help_messages m JOIN ai_runs r ON r.id = m.run_id"
        " WHERE m.thread_id = ? AND r.status = 'running'",
        (thread_id,),
    ).fetchone()
    return row is not None


# ---- 今の状態の写し ------------------------------------------------------------------------


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + "\n…（以下略）"


def context(conn: sqlite3.Connection, strategy_dir: Path) -> str:
    """AI に渡す、今の状態の写し（宛先・本文・パスワードは入れない）。"""
    leads = dict(conn.execute("SELECT eligibility, COUNT(*) FROM leads GROUP BY eligibility"))
    drafts = dict(conn.execute("SELECT status, COUNT(*) FROM drafts GROUP BY status"))
    lines = [
        "## 今の状態",
        f"- 試験モード：{'オン' if settings_mod.get(conn, 'test_mode') == '1' else 'オフ（本番）'}"
        f" / 自動送信：{'オン' if settings_mod.get(conn, 'auto_send') == '1' else 'オフ'}",
        f"- 営業の設定の版：{strategy.current_version(conn)}",
        f"- リード：{sum(leads.values())} 件（送信対象 {leads.get('ok', 0)}・"
        f"連絡先なし {leads.get('no_contact', 0)}・営業お断り {leads.get('no_solicit', 0)}）",
        f"- 下書き：承認待ち {drafts.get('draft', 0)}・承認済み {drafts.get('approved', 0)}・"
        f"送信済み {drafts.get('sent', 0)}",
    ]
    templates = strategy.list_templates(strategy_dir)
    if templates:
        lines.append("\n## 文面の型（profile/strategy/templates/）")
        for t in templates[:6]:
            target = f"使う相手：{t.target}" if t.target else "すべての相手"
            lines.append(f"### {t.name}（templates/{t.file}・{target}）\n{_clip(t.body, 700)}")
    for name, limit in (("messaging.md", 2500), ("targeting.md", 2000)):
        path = strategy_dir / name
        if path.is_file():
            lines.append(f"\n## profile/strategy/{name}\n{_clip(path.read_text('utf-8'), limit)}")
    return "\n".join(lines)


# ---- 話す・実行する ------------------------------------------------------------------------


def parse_reply(text: str) -> tuple[str, str]:
    """AI の答えを（返事, 確かめてきた作業）に分ける。作業がなければ空。"""
    action = ""
    m = _ACTION_RE.search(text)
    if m:
        try:
            raw = json.loads(m.group(1))
        except json.JSONDecodeError:
            raw = {}
        if isinstance(raw, dict):
            action = str(raw.get("do") or "").strip()[:600]
    reply = _ACTION_RE.sub("", text).strip()
    return reply, action


def say(
    conn: sqlite3.Connection,
    runner: airun.Runner,
    strategy_dir: Path,
    text: str,
    screen: str = "",
    clock: Clock = system_clock,
) -> int:
    """利用者の言葉を、読むだけの形で AI に送る。答えは refresh() で受け取る。"""
    text = text.strip()[:MAX_TEXT]
    if not text:
        raise ValidationError("empty_message", "AI に伝えることを書いてください")
    tool = settings_mod.get(conn, "ai_tool")
    thread = current_thread(conn, tool, clock)
    if pending(conn, thread["id"]):
        raise StateError("ai_busy", "AI が答えています。答えが出てから送ってください")
    parts = [ASK_RULES, airun.URL_RULE]
    if screen:
        parts.append(f"利用者は「{screen[:100]}」の画面を見ています。")
    if not thread["session_ref"]:
        parts.append(context(conn, strategy_dir))  # 会話の最初だけ（続きでは AI が覚えている）
    else:
        parts.append(
            "（今の状態が変わっていることがあります。必要ならファイルを読み直してください）"
        )
    parts.append(f"利用者の言葉：\n{text}")
    run_id = runner.start(
        tool,
        "ask",
        screen=screen[:100],
        prompt="\n\n".join(parts),
        resume=thread["session_ref"],
        readonly=True,
        read_urls_in=text,
    )
    _add(conn, thread["id"], "user", text, screen=screen[:100], clock=clock)
    _add(conn, thread["id"], "ai", "", run_id=run_id, clock=clock)
    return run_id


def do_action(
    conn: sqlite3.Connection, runner: airun.Runner, message_id: int, clock: Clock = system_clock
) -> int:
    """AI が確かめてきた作業を、利用者が「実行する」と決めたときに行う（同じ会話の続きで）。"""
    row = conn.execute(
        "SELECT m.*, t.tool, t.session_ref FROM ai_help_messages m"
        " JOIN ai_help_threads t ON t.id = m.thread_id WHERE m.id = ?",
        (message_id,),
    ).fetchone()
    if row is None or not row["action"]:
        raise ValidationError("no_action", "実行できる作業がありません")
    if row["done_run_id"]:
        raise StateError("already_done", "この作業は、もう頼みました")
    if row["id"] != last_turn_id(conn, row["thread_id"]):
        raise StateError(
            "stale_action",
            "前に確かめた作業です。会話が先に進んでいるので、実行できません",
            hint="もう一度、AI にしてほしいことを伝えてください",
        )
    if pending(conn, row["thread_id"]):
        raise StateError("ai_busy", "AI が答えています。終わってから押してください")
    prompt = "\n\n".join([airun.RULES, DO_RULES, f"作業：\n{row['action']}", airun.REPORT])
    run_id = runner.start(
        row["tool"], "ask_do", screen="AI の窓", prompt=prompt, resume=row["session_ref"]
    )
    with conn:
        conn.execute(
            "UPDATE ai_help_messages SET done_run_id = ? WHERE id = ?", (run_id, message_id)
        )
    _add(conn, row["thread_id"], "note", "「この内容で実行する」を押しました", clock=clock)
    _add(conn, row["thread_id"], "ai", "", run_id=run_id, clock=clock)
    return run_id


def refresh(conn: sqlite3.Connection, thread_id: int, clock: Clock = system_clock) -> None:
    """終わった AI の答えを、会話に入れる。"""
    rows = conn.execute(
        "SELECT m.id, r.task, r.status, r.result, r.error, r.session_ref FROM ai_help_messages m"
        " JOIN ai_runs r ON r.id = m.run_id"
        " WHERE m.thread_id = ? AND m.role = 'ai' AND m.text = '' AND r.status != 'running'",
        (thread_id,),
    ).fetchall()
    for mid, task, status, result, error, session in rows:
        action = ""
        if status == "done":
            reply, action = parse_reply(str(result or ""))
            if task == "ask_do":
                action = ""  # 作業のあとの報告からは、続けて作業させない
            reply = reply or "（答えが空でした。もう一度送ってください）"
        elif status == "stopped":
            reply = "止めました。"
        else:
            reply = str(error or "AI の答えを受け取れませんでした。もう一度送ってください")
        with conn:
            conn.execute(
                "UPDATE ai_help_messages SET text = ?, action = ? WHERE id = ?",
                (reply, action, mid),
            )
            if session:
                conn.execute(
                    "UPDATE ai_help_threads SET session_ref = ? WHERE id = ? AND session_ref = ''",
                    (str(session)[:200], thread_id),
                )
