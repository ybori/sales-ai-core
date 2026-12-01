"""AI の作業の進み具合（バーと「今していること」）。

- 数えられる作業は、本当の数で進める。リスト集めは「作業中に増えた送信対象 / 始めたときの目標」、
  文面作りは「作業中に作った下書き / 始めたときの今日作る数」
- 数えられない作業（レポートなど）は、動いていることだけを示す
- AI の細かい動き（ファイルを読む・コマンドを実行…）は、利用者の言葉に言い換えて最新の1つだけ出す
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from typing import Any

from salesai.clock import parse_iso

#: AI の動き（作業の記録の文）→ 利用者に見せる「今していること」。上から順に当てる
_ACTIVITY: tuple[tuple[str, str], ...] = (
    ("salesai lead precheck", "サイトを確かめています"),
    ("salesai lead add", "リストに登録しています"),
    ("salesai lead update", "調べたことを書き足しています"),
    ("salesai lead seen", "前に調べた会社かを確かめています"),
    ("salesai lead reject", "合わない会社を外しています"),
    ("salesai lead candidates", "候補をまとめています"),
    ("salesai lead searches", "探し方を記録しています"),
    ("salesai lead today", "今日の目標を確かめています"),
    ("salesai lead list", "リストを確かめています"),
    ("salesai houjin", "法人番号で会社を確かめています"),
    ("salesai draft put", "文面を書いています"),
    ("salesai draft list", "下書きを確かめています"),
    ("salesai report", "成果を集計しています"),
    ("salesai sheet", "スプレッドシート用のファイルを作っています"),
    ("salesai strategy", "営業の設定を確かめて保存しています"),
    ("営業ロジックを確定", "営業の設定を保存しています"),
    ("営業ロジックを検査", "営業の設定を確かめています"),
    ("営業ロジックを編集", "営業の設定を書き換えています"),
    ("Web を検索", "Web で探しています"),
    ("Web のページを読む", "サイトを読んでいます"),
    ("ファイルを読む", "手順と設定を読んでいます"),
    ("ファイルの中を探す", "手順と設定を読んでいます"),
    ("AI ツールに頼みました", "準備しています"),
)

#: 件数で進み具合を数える作業
COUNTED = ("collect", "draft")


def activity(event_text: str) -> str:
    for key, label in _ACTIVITY:
        if key in event_text:
            return label
    return "作業しています"


def goal_for(conn: sqlite3.Connection, task: str, now: datetime) -> tuple[int, str]:
    """作業を始めるときの今日の目標と、その内訳の説明。数えない作業は (0, "")。"""
    if task not in COUNTED:
        return 0, ""
    from salesai import leads, sender

    capacity, planned = sender.planning_capacity(conn, now)
    cap = capacity["email"] + capacity["form"]
    # 送信アドレスを登録する前は、1つ登録したときの枠で数える
    cap_text = f"送信アドレスを1つ登録したときの枠 {cap} 件" if planned else f"送れる枠 {cap} 件"
    if task == "collect":
        stock = leads.sendable_stock(conn)
        have = stock["email"] + stock["form"]
        need = sum(max(capacity[k] - stock[k], 0) for k in ("email", "form"))
        return (
            need,
            f"今日の目標：送信対象を {need} 件（{cap_text} − まだ送っていない {have} 件）",
        )
    pending = leads.pending_drafts(conn)
    waiting = pending["email"] + pending["form"]
    # 文面を作れる相手（送信対象。まだ送っていない下書きのある相手も含む）より多くは作れない
    stock = leads.sendable_stock(conn)
    todo = sum(max(min(capacity[k], stock[k]) - pending[k], 0) for k in ("email", "form"))
    full = sum(max(capacity[k] - pending[k], 0) for k in ("email", "form"))
    if todo < full:
        have = stock["email"] + stock["form"]
        return todo, (
            f"今日作る数：{todo} 件（文面を作れる相手 {have} 件"
            f" − まだ送っていない下書き {waiting} 件。"
            f"{cap_text}。もっと作るには、先にリストを集めます）"
        )
    return todo, f"今日作る数：{todo} 件（{cap_text} − まだ送っていない下書き {waiting} 件）"


def _elapsed(start: str, end: str) -> str:
    try:
        sec = max(int((parse_iso(end) - parse_iso(start)).total_seconds()), 0)
    except (ValueError, TypeError):
        return ""
    h, rest = divmod(sec, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def view(run: dict[str, Any], outcome: dict[str, Any], now: str) -> dict[str, Any]:
    """画面に出す進み具合。outcome は airun.outcome() の結果（作業中に増えたもの）。"""
    task = str(run.get("task") or "")
    status = str(run.get("status") or "")
    goal = int(run.get("goal") or 0)
    value = int(outcome["sendable"] if task == "collect" else outcome["drafts"])
    counted = task in COUNTED and goal > 0
    if counted:
        percent = min(100, round(100 * value / goal))
    elif status == "done":
        percent = 100
    else:
        percent = 0
    events = run.get("events") or []
    if status == "running":
        last = str(events[-1]["text"]) if events else ""
        now_text = activity(last)
        if now_text == "サイトを確かめています":
            n = sum(1 for e in events if "salesai lead precheck" in str(e["text"]))
            now_text = f"サイトを確かめています（{n} 社目）"
    elif status == "done":
        now_text = outcome["summary"] or "終わりました"
        if counted and value < goal:
            now_text += (
                f"。今日の目標（{goal} 件）には届きませんでした。"
                "理由は下の「AI の報告」を見てください"
            )
    elif status == "stopped":
        now_text = "止めました。ここまでにできた分は残っています"
    else:
        reason = re.sub(r"\s+", " ", str(run.get("error") or "")).strip()
        now_text = (reason or "止まりました") + "。ここまでにできた分は残っています"
    return {
        "counted": counted,
        "goal": goal,
        "value": value,
        "percent": percent,
        "note": str(run.get("goal_note") or ""),
        "now": now_text,
        "checked": int(outcome["leads"]) + int(outcome["rejects"]),
        "rejected": int(outcome["rejects"]),
        "elapsed": _elapsed(str(run.get("started_at") or ""), str(run.get("finished_at") or now)),
        "show_counts": task in ("collect", "night"),
    }
