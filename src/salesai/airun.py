"""AI ツールに作業を頼む（FR-16、開発ドキュメント 3.13、T-25）。

AI ツールのコマンド版を、作業フォルダを作業場所にして裏で動かす。許す操作は、作業フォルダの
salesai コマンドと、営業先サイトの閲覧と、営業ロジック（profile/strategy/）の編集だけ。
画面に出す記録には、会社名・宛先・本文を入れない（何をしたかの種類だけ）。

パスワードが要る作業（返信の確認・送信）は AI に頼まず、営業AI が自分で行う。
Codex の砂場の中からは OS のキーチェーンを読めないため。
"""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from salesai import aitools, collectloop, db, pagecheck, procjob
from salesai.clock import Clock, iso, system_clock
from salesai.errors import StateError

#: 頼める作業。（画面の名前, 頼む内容）
TASKS: dict[str, tuple[str, str]] = {
    "collect": (
        "リストを集める",
        "list-collect スキルの手順で、今日の送れる枠に届くまでリストを集めてください。",
    ),
    "draft": ("文面を作る", "draft スキルの手順で、今日作る数まで下書きを作ってください。"),
    "sheet": (
        "スプレッドシートに書き出す",
        "sheet-sync スキルの手順で、シートの7つのタブを1つの .xlsx に書き出してください。",
    ),
    "report": ("レポートを見る", "report スキルの手順で、今週の結果を短くまとめてください。"),
    "night": (
        "夜の作業",
        "routine スキルの「夜」の手順で、リスト集め・採点・下書きをしてください。"
        "更新・返信の確認・送信は営業AI が自分で行うので、しないでください。",
    ),
    "weekly": (
        "週次の振り返り",
        "routine スキルの「毎週」の手順で、振り返りと改善案をまとめてください（確定はしない）。",
    ),
    "monthly": ("月次の集計", "routine スキルの「毎月」の手順で、その月の実績を集計してください。"),
    "ask": ("AI に質問", ""),
    "ask_do": ("AI の窓で頼んだ作業", ""),
    "chat": ("営業の設定を AI と決める", ""),
}

RULES = (
    "あなたは営業AI の作業フォルダで動いています。AGENTS.md の決まりを必ず守ってください"
    "（DB を直接読み書きしない・下書きを承認しない・パスワードを扱わない・自動送信モードを"
    "切り替えない・利用条件に同意しない・アンインストールしない）。"
    "営業AI のコマンドは ./salesai（Windows は .\\salesai.cmd）か uv run salesai で呼んでください。"
    "この依頼はアプリの画面から送られていて、途中で質問に答えられません。確認を待たずに、"
    "頼まれた範囲で最後まで行ってください（営業ロジックを変えたら確定まで。あとで戻せます）。"
    "決まりでしてはいけないことは行わず、できなかったと報告してください。"
)
REPORT = "終わったら、何をしたかを日本語で短く報告してください（会社名・宛先・本文は書かない）。"

#: Claude Code に許す操作（これ以外は聞かずに断る：--permission-mode dontAsk）
CLAUDE_ALLOWED = (
    "Bash(./salesai:*)",
    "Bash(uv run salesai:*)",
    "Bash(./salesai.cmd:*)",
    "Bash(.\\salesai.cmd:*)",
    "Read",
    "Glob",
    "Grep",
    "Skill",
    "TodoWrite",
    "WebSearch",
    "WebFetch",
    "Edit(profile/strategy/**)",
    "Write(profile/strategy/**)",
)

#: 会話で営業の設定を決めるときに許す操作（読む・Web の検索と閲覧だけ。ファイルは書かない）
CLAUDE_CHAT_ALLOWED = ("Read", "Glob", "Grep", "WebSearch", "WebFetch")

#: 相談の窓（読むだけの形）で、利用者が URL を書いたときの決まり
URL_RULE = (
    "利用者が URL を書いたら、営業AI が読んだページの文章が下に付いていれば、それを使う。"
    "付いていないか、読めなかったと書いてあれば、Web のページを開く機能"
    "（Claude Code は WebFetch、Codex は web_search でそのページを開く）で開いて読む。"
    "ただし、サイトが断っているページと SNS のページは、開き直さない。"
    "ブラウザの操作や、シェルのコマンド（curl など）は使えないので試さない。"
    "開けなければ、同じサイトのトップページを開くか、サイトの名前やドメインで Web 検索し、"
    "読めたことだけを使う。どれも読めなければ、開けなかったことをはっきり伝え、"
    "ページの文章を貼ってもらう。読んでいないページの中身は、推測して書かない。"
)

LIMIT_WORDS = ("usage limit", "rate limit", "limit reached", "quota", "利用上限", "上限に達")
MAX_EVENTS = 500


def prompt_for(task: str, screen: str = "", question: str = "") -> str:
    body = TASKS[task][1]
    parts = [RULES]
    if screen:
        parts.append(f"利用者は営業AI の「{screen}」の画面から頼んでいます。")
    if task == "ask":
        parts.append(f"利用者からの質問・依頼です：\n{question.strip()}")
    else:
        parts.append(body)
    parts.append(REPORT)
    return "\n\n".join(parts)


def build_command(
    tool: str, cmd: list[str], workspace: Path, resume: str = "", readonly: bool = False
) -> list[str]:
    """AI ツールを動かす引数。依頼文は標準入力で渡す。

    resume があれば、その会話の続きから再開する。readonly なら、読むことと Web の閲覧だけを許す。
    """
    if tool == "claude":
        allowed = CLAUDE_CHAT_ALLOWED if readonly else CLAUDE_ALLOWED
        args = [
            *cmd,
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--permission-mode",
            "dontAsk",
            "--allowedTools",
            ",".join(allowed),
        ]
        return [*args, "--resume", resume] if resume else args
    sandbox = (
        ["--sandbox", "read-only"]
        if readonly
        else [
            "--sandbox",
            "workspace-write",
            "-c",
            "sandbox_workspace_write.network_access=true",
        ]
    )
    common = [
        *cmd,
        "exec",
        "--skip-git-repo-check",
        *sandbox,
        "-c",
        'approval_policy="never"',
        "-c",
        'web_search="live"',
    ]
    if resume:
        return [*common, "resume", "--json", resume, "-"]
    return [*common, "--json", "-C", str(workspace), "-"]


# ---- 出力の読み取り（画面に出すのは種類だけ） -----------------------------------------------

_SALESAI_RE = re.compile(r"(?:\./salesai(?:\.cmd)?|\.\\salesai\.cmd|uv run salesai)\s+(.*)")
COMMAND_LABELS = {
    "lead add": "リードを登録",
    "lead list": "リードを確かめる",
    "lead today": "今日の目標を確かめる",
    "lead update": "リードを更新",
    "lead recheck": "「営業お断り」を確かめ直す",
    "draft put": "下書きを保存",
    "draft list": "下書きを確かめる",
    "replies sync": "返信を取り込む",
    "report": "集計を確かめる",
    "send": "送信",
    "doctor": "診断",
    "routine start": "定期実行を始める",
    "routine finish": "定期実行の記録を残す",
    "routine status": "定期実行の状態を確かめる",
    "strategy validate": "営業ロジックを検査",
    "strategy commit": "営業ロジックを確定",
    "sheet export": "スプレッドシートに書き出す",
    "form map-put": "フォームの対応表を保存",
}


def describe_command(command: str) -> str:
    """シェルのコマンドを、画面に出してよい短い説明にする（引数の中身は出さない）。"""
    m = _SALESAI_RE.search(command)
    if not m:
        return "コマンドを実行"
    words = [w.strip("'\";") for w in re.split(r"[|;&]", m.group(1))[0].split()]
    # 引数の印（--json）や、シェルのつなぎ（2>&1 |）は読み飛ばす
    words = [w for w in words if w and not w.startswith("-") and not set(w) & set("&|<>")][:2]
    for n in (2, 1):
        key = " ".join(words[:n])
        if key in COMMAND_LABELS:
            return f"{COMMAND_LABELS[key]}（salesai {key}）"
    return f"営業AI のコマンド（salesai {' '.join(words[:2])}）".replace("（salesai ）", "")


TOOL_LABELS = {
    "Read": "ファイルを読む",
    "Glob": "ファイルを探す",
    "Grep": "ファイルの中を探す",
    "WebSearch": "Web で検索",
    "WebFetch": "Web ページを確かめる",
    "Edit": "営業ロジックを編集",
    "Write": "営業ロジックを編集",
    "Skill": "スキルを読む",
    "TodoWrite": "手順を整理",
}


@dataclass
class Parsed:
    events: list[str]
    result: str | None = None
    error: str | None = None
    #: AI ツールの会話の番号（続きから再開するのに使う）
    session: str | None = None


def parse_line(tool: str, line: str) -> Parsed:
    """AI ツールの出力の1行（JSON）から、画面に出す記録と最後の報告を取り出す。"""
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return Parsed([])
    if not isinstance(obj, dict):
        return Parsed([])
    if tool == "claude":
        return _parse_claude(obj)
    return _parse_codex(obj)


def _parse_claude(obj: dict[str, Any]) -> Parsed:
    kind = obj.get("type")
    if kind == "system" and obj.get("session_id"):
        return Parsed([], session=str(obj["session_id"]))
    if kind == "assistant":
        events = []
        for part in (obj.get("message") or {}).get("content") or []:
            if isinstance(part, dict) and part.get("type") == "tool_use":
                name = str(part.get("name", ""))
                if name == "Bash":
                    events.append(
                        describe_command(str((part.get("input") or {}).get("command", "")))
                    )
                else:
                    events.append(TOOL_LABELS.get(name, "作業"))
        return Parsed(events)
    if kind == "result":
        text = str(obj.get("result") or "")
        if obj.get("is_error") or obj.get("subtype") not in (None, "success"):
            return Parsed([], error=text or str(obj.get("subtype") or "エラー"))
        return Parsed([], result=text)
    return Parsed([])


def _parse_codex(obj: dict[str, Any]) -> Parsed:
    kind = str(obj.get("type", ""))
    item = obj.get("item") if isinstance(obj.get("item"), dict) else {}
    assert isinstance(item, dict)  # noqa: S101
    itype = str(item.get("type", ""))
    if kind == "thread.started" and obj.get("thread_id"):
        return Parsed([], session=str(obj["thread_id"]))
    if kind == "item.completed":
        if itype == "command_execution":
            return Parsed([describe_command(str(item.get("command", "")))])
        if itype == "web_search":
            return Parsed(["Web で検索"])
        if itype == "file_change":
            raw = item.get("changes")
            changes: list[Any] = raw if isinstance(raw, list) else []
            paths = [str(c.get("path", "")) for c in changes if isinstance(c, dict)]
            if any("profile/strategy" in p.replace("\\", "/") for p in paths):
                return Parsed(["営業ロジックを編集"])
            return Parsed(["作業用のファイルを書く"])
        if itype == "agent_message":
            return Parsed([], result=str(item.get("text", "")))
    if kind in ("error", "turn.failed"):
        err = obj.get("message") or (obj.get("error") or {}).get("message") or "エラー"
        return Parsed([], error=str(err))
    return Parsed([])


def is_limit(text: str) -> bool:
    """利用枠の上限で止まったときのエラーか。"""
    low = text.lower()
    return any(w in low for w in LIMIT_WORDS)


def backup_tool(conn: sqlite3.Connection, tool: str) -> str:
    """併用するとき、tool の利用枠が上限に達したら引き継ぐ、もう片方の AI ツール。なければ空。"""
    from salesai import settings

    if settings.get(conn, "ai_backup") != "1":
        return ""
    return next((t for t in aitools.TOOLS if t != tool), "")


def friendly_error(text: str) -> str:
    low = text.lower()
    if any(w in low for w in LIMIT_WORDS):
        return "AI ツールの利用枠の上限に達しました。時間をおいてから、もう一度頼んでください"
    return (
        "AI ツールの作業が途中で止まりました。"
        "もう一度頼むか、「AI ツールと接続」の画面で確かめてください"
    )


# ---- 実行 ----------------------------------------------------------------------------------


@dataclass
class _Using:
    """いま頼んでいる AI ツール（利用枠の上限で、もう片方に切り替わる）。"""

    tool: str
    cmd: list[str]
    argv: list[str]
    switched: bool = False


class Runner:
    """AI ツールへの依頼を1つずつ裏で動かし、記録を DB に残す。"""

    def __init__(self, db_path: Path, workspace: Path, clock: Clock = system_clock) -> None:
        self.db_path = db_path
        self.workspace = workspace
        self.clock = clock
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._run_id: int | None = None
        self._stopped = False
        self._reading = False
        self._thread: threading.Thread | None = None
        self._can_switch = False
        self._readonly = False
        #: 小分けに集めるとき、この作業で登録する件数（None なら今日の目標まで）
        self.target: int | None = None
        #: テストで差し替える
        self.find: Callable[[str], list[str] | None] = lambda tool: aitools.find(
            tool, workspace=self.workspace
        )

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(
        self,
        tool: str,
        task: str,
        screen: str = "",
        question: str = "",
        *,
        prompt: str = "",
        resume: str = "",
        readonly: bool = False,
        read_urls_in: str = "",
    ) -> int:
        """AI に頼む。read_urls_in（利用者の言葉）に URL があれば、ページを読んで依頼文に添える。"""
        if tool not in aitools.TOOLS:
            raise StateError(
                "ai_not_connected",
                "AI ツールにまだ接続していません",
                hint="「AI ツールと接続」の画面で、Claude Code か Codex を選んでください",
            )
        if task not in TASKS:
            raise StateError("unknown_task", "頼めない作業です")
        if task in ("chat", "ask_do") and not prompt.strip():
            raise StateError("empty_question", "AI に伝えることを書いてください")
        if task == "ask" and not question.strip() and not prompt.strip():
            raise StateError("empty_question", "質問・依頼を書いてください")
        cmd = self.find(tool)
        if cmd is None:
            raise StateError(
                "ai_not_installed",
                f"{aitools.LABELS[tool]} が見つかりません",
                hint="「AI ツールと接続」の画面で、導入とログインを確かめてください",
            )
        with self._lock:
            if self.running:
                raise StateError(
                    "ai_busy",
                    "AI がほかの作業をしています",
                    hint="終わるか、止めてから頼んでください",
                )
            label = TASKS[task][0]
            conn = db.open_db(self.db_path)
            try:
                with conn:
                    cur = conn.execute(
                        "INSERT INTO ai_runs(tool, task, label, status, started_at, screen)"
                        " VALUES (?, ?, ?, 'running', ?, ?)",
                        (tool, task, label, iso(self.clock()), screen[:100]),
                    )
                run_id = int(cur.lastrowid or 0)
            finally:
                conn.close()
            self._run_id = run_id
            self._stopped = False
            argv = build_command(tool, cmd, self.workspace, resume=resume, readonly=readonly)
            # 会話の続き（resume）は、その AI ツールの中でしか続けられないので、引き継がない
            self._can_switch = not resume
            self._readonly = readonly
            prompt = prompt or prompt_for(task, screen, question)
            if task in collectloop.CHUNKED:
                first = (
                    collectloop.CHUNK
                    if self.target is None
                    else min(collectloop.CHUNK, self.target)
                )
                prompt = f"{prompt}\n\n{collectloop.clause(first)}"
            self._thread = threading.Thread(
                target=self._work,
                args=(run_id, tool, cmd, argv, prompt, read_urls_in, task),
                daemon=True,
            )
            self._thread.start()
            return run_id

    def _event(self, conn: sqlite3.Connection, run_id: int, text: str) -> None:
        n = conn.execute(
            "SELECT COUNT(*) FROM ai_run_events WHERE run_id = ?", (run_id,)
        ).fetchone()[0]
        if n >= MAX_EVENTS:
            return
        with conn:
            conn.execute(
                "INSERT INTO ai_run_events(run_id, at, text) VALUES (?, ?, ?)",
                (run_id, iso(self.clock()), text[:200]),
            )

    def _read_pages(self, conn: sqlite3.Connection, run_id: int, text: str) -> str:
        if not pagecheck.chat_urls(text):
            return ""
        self._event(conn, run_id, "Web ページを読み込んでいます")
        self._reading = True
        try:
            return pagecheck.read_for_chat(text, stopped=lambda: self._stopped)
        except Exception:  # 読めなくても、相談は続ける
            return ""
        finally:
            self._reading = False

    def _run_tool(
        self,
        conn: sqlite3.Connection,
        run_id: int,
        tool: str,
        cmd: list[str],
        argv: list[str],
        prompt: str,
    ) -> tuple[str, str, str]:
        """AI ツールを1回動かし、（最後の報告, エラー, 会話の番号）を返す。"""
        result = error = session = ""
        env = aitools.tool_env(cmd)
        env["SALESAI_HOME"] = str(self.workspace)
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=self.workspace,
                env=env,
                **procjob.popen_options(),
            )
        except OSError as e:
            return "", f"AI ツールを動かせませんでした（{type(e).__name__}）", ""
        self._proc = proc
        if proc.stdin is not None:
            try:
                proc.stdin.write(prompt)
                proc.stdin.close()
            except OSError:
                pass
        self._event(conn, run_id, "AI ツールに頼みました")
        raw_tail: list[str] = []
        if proc.stdout is not None:
            for line in proc.stdout:
                parsed = parse_line(tool, line.strip())
                if not parsed.events and parsed.result is None and parsed.error is None:
                    raw_tail = [*raw_tail[-5:], line.strip()]
                for text in parsed.events:
                    self._event(conn, run_id, text)
                if parsed.session:
                    session = parsed.session
                if parsed.result is not None:
                    result = parsed.result
                if parsed.error is not None:
                    error = parsed.error
        code = proc.wait()
        self._proc = None
        if code != 0 and not error and not self._stopped:
            error = "\n".join(raw_tail) or f"終了コード {code}"
        return result, error, session

    def _more_rounds(
        self,
        conn: sqlite3.Connection,
        run_id: int,
        task: str,
        run_tool: Callable[[str], tuple[str, str, str]],
        first_start: str,
    ) -> tuple[list[str], str, int, list[str]]:
        """リスト集めを小分けにして、続きを頼む。（回ごとの報告, エラー, 回数, 品質の知らせ）。"""
        from salesai import strategy
        from salesai.paths import Paths

        strategy_dir = Paths(self.workspace).strategy
        priorities = strategy.priorities(strategy_dir)
        reports: list[str] = []
        notes: list[str] = []
        error = ""
        rounds = 1
        added_total = 0
        round_start = first_start
        while True:
            now = iso(self.clock())
            problems, stop = collectloop.quality(conn, round_start, now, priorities)
            notes += [p for p in problems if p not in notes]
            added = collectloop.counted_added(conn, round_start, now)
            added_total += added
            if stop or self._stopped or added == 0 or rounds >= collectloop.MAX_ROUNDS:
                break
            if self.target is not None:
                left = self.target - added_total
            else:
                left = collectloop.remaining(conn, strategy_dir, self.clock())
            if left <= 0:
                break
            rounds += 1
            round_start = iso(self.clock())
            self._event(conn, run_id, f"続けてリストを集めます（{rounds} 回目）")
            prompt = "\n\n".join(
                [
                    RULES,
                    TASKS["collect"][1],
                    collectloop.clause(min(collectloop.CHUNK, left)),
                    REPORT,
                ]
            )
            result, error, _ = run_tool(prompt)
            if result:
                reports.append(f"（{rounds} 回目）{result}")
            if error or self._stopped:
                return reports, error, rounds, notes
        stopped_for_quality = bool(notes) and stop
        if stopped_for_quality:
            notes.append(STOPPED_FOR_QUALITY)
        if task == "night" and rounds > 1 and not self._stopped and not stopped_for_quality:
            # 夜の作業は、最初の回だけ文面まで作っている。続きで集めた相手の文面を作る
            self._event(conn, run_id, "続けて集めた相手の文面を作ります")
            result, error, _ = run_tool(prompt_for("draft"))
            if result:
                reports.append(f"（文面）{result}")
        return reports, error, rounds, notes

    def _work(
        self,
        run_id: int,
        tool: str,
        cmd: list[str],
        argv: list[str],
        prompt: str,
        read_urls_in: str = "",
        task: str = "",
    ) -> None:
        conn = db.open_db(self.db_path)
        result = ""
        error = ""
        session = ""
        rounds = 1
        notes: list[str] = []
        try:
            pages = self._read_pages(conn, run_id, read_urls_in)
            if self._stopped:
                return
            if pages:
                prompt = f"{prompt}\n\n{pages}"
            first_start = iso(self.clock())
            using = _Using(tool, cmd, argv)

            def run_tool(text: str) -> tuple[str, str, str]:
                """1回頼む。利用枠の上限で止まったら、併用しているもう片方に引き継いで頼み直す。"""
                got = self._run_tool(conn, run_id, using.tool, using.cmd, using.argv, text)
                if not (got[1] and is_limit(got[1])) or self._stopped or using.switched:
                    return got
                other = backup_tool(conn, using.tool) if self._can_switch else ""
                other_cmd = self.find(other) if other else None
                if other_cmd is None:
                    return got
                self._event(
                    conn,
                    run_id,
                    f"{aitools.LABELS[using.tool]} の利用枠が上限に達したため、"
                    f"{aitools.LABELS[other]} に引き継いで続けます",
                )
                _close_routines(conn, first_start, self.clock)
                using.tool, using.cmd, using.switched = other, other_cmd, True
                using.argv = build_command(
                    other, other_cmd, self.workspace, readonly=self._readonly
                )
                with conn:
                    conn.execute("UPDATE ai_runs SET tool = ? WHERE id = ?", (other, run_id))
                return self._run_tool(conn, run_id, other, other_cmd, using.argv, text)

            result, error, session = run_tool(prompt)
            if task in collectloop.CHUNKED and not error and not self._stopped:
                reports, error, rounds, notes = self._more_rounds(
                    conn, run_id, task, run_tool, first_start
                )
                result = "\n\n".join([result, *reports]) if reports else result
                if notes:
                    self._event(conn, run_id, "集めたリストの品質の点検で、気になる点がありました")
        finally:
            status = "stopped" if self._stopped else ("failed" if error else "done")
            shown = friendly_error(error) if error and not self._stopped else ""
            with conn:
                conn.execute(
                    "UPDATE ai_runs SET status = ?, finished_at = ?, result = ?, error = ?,"
                    " session_ref = ?, rounds = ?, quality = ? WHERE id = ?",
                    (
                        status,
                        iso(self.clock()),
                        result[-8000:],
                        shown,
                        session[:200],
                        rounds,
                        "\n".join(notes)[:2000],
                        run_id,
                    ),
                )
            conn.close()
            self._proc = None

    def stop(self) -> bool:
        proc = self._proc
        if proc is None and self._reading:
            self._stopped = True
            return True
        if proc is None or proc.poll() is not None:
            return False
        self._stopped = True
        procjob.kill_tree(proc)
        return True

    def wait(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)


def _close_routines(conn: sqlite3.Connection, since: str, clock: Clock) -> None:
    """引き継ぐ前に、止まった AI が始めた定期実行の記録を閉じる（引き継いだ AI が始め直せる）。"""
    from salesai import routine

    rows = conn.execute(
        "SELECT id FROM routine_runs WHERE status = 'running' AND started_at >= ?", (since,)
    ).fetchall()
    for row in rows:
        with conn:
            routine.finish(
                conn,
                int(row[0]),
                "stopped",
                "AI ツールの利用枠が上限に達したため、もう片方の AI ツールに引き継ぎました",
                clock(),
            )


def get_run(conn: sqlite3.Connection, run_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM ai_runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        return None
    out = dict(row)
    out["events"] = [
        dict(r)
        for r in conn.execute(
            "SELECT at, text FROM ai_run_events WHERE run_id = ? ORDER BY id", (run_id,)
        ).fetchall()
    ]
    return out


#: 作業ごとの、結果を見る場所（DB の増え方で分からない作業）
STOPPED_FOR_QUALITY = "手を抜いて集めた印なので、続きは頼まずに止めました"

RESULT_PAGES = {
    "report": ("/report", "レポートを見る"),
    "weekly": ("/report", "レポートを見る"),
    "monthly": ("/report", "レポートを見る"),
    "sheet": ("/export/sheets.xlsx", "スプレッドシート用のファイルを取り出す（.xlsx）"),
}


def outcome(conn: sqlite3.Connection, run: dict[str, Any], now: str = "") -> dict[str, Any]:
    """作業のあいだに増えたもの（リード・外した会社・下書き・営業の設定の版）と、見る場所。

    AI の報告の文ではなく、DB の記録から数える。
    """
    start = str(run.get("started_at") or "")
    end = str(run.get("finished_at") or now or "9999")

    def count(sql: str) -> int:
        return int(conn.execute(sql, (start, end)).fetchone()[0] or 0)

    leads = count("SELECT COUNT(*) FROM leads WHERE created_at >= ? AND created_at <= ?")
    sendable = count(
        "SELECT COUNT(*) FROM leads WHERE created_at >= ? AND created_at <= ?"
        " AND eligibility = 'ok'"
    )
    rejects = count("SELECT COUNT(*) FROM lead_rejects WHERE created_at >= ? AND created_at <= ?")
    drafts = count("SELECT COUNT(*) FROM drafts WHERE created_at >= ? AND created_at <= ?")
    versions = [
        int(r[0])
        for r in conn.execute(
            "SELECT version FROM strategy_versions WHERE created_at >= ? AND created_at <= ?"
            " ORDER BY version",
            (start, end),
        )
    ]
    links: list[tuple[str, str]] = []
    if leads:
        links.append((f"/leads?since={start}&sort=new", f"登録したリード {leads} 件をリストで見る"))
    if drafts:
        links.append(("/queue", f"作った下書き {drafts} 件を承認待ちで見る"))
    if versions:
        links.append(("/history", f"営業の設定の変更（v{versions[-1]}）を変更の履歴で見る"))
    page = RESULT_PAGES.get(str(run.get("task") or ""))
    if page and run.get("status") == "done":
        links.append(page)
    parts = []
    if leads:
        parts.append(f"登録 {leads}（送信対象 {sendable}）")
    if rejects:
        parts.append(f"外した {rejects}")
    if drafts:
        parts.append(f"下書き {drafts}")
    if versions:
        parts.append(f"営業の設定を v{versions[-1]} に変更")
    return {
        "leads": leads,
        "sendable": sendable,
        "rejects": rejects,
        "drafts": drafts,
        "versions": versions,
        "links": links,
        "summary": "・".join(parts),
    }


def recent_runs(
    conn: sqlite3.Connection, limit: int = 10, conversations: bool = True
) -> list[dict[str, Any]]:
    """最近の依頼。conversations=False なら、会話の1回ごと（営業の設定の会話・質問）を除く。"""
    rows = conn.execute(
        "SELECT id, tool, task, label, status, started_at, finished_at, error FROM ai_runs"
        " WHERE ? OR task NOT IN ('chat', 'ask') ORDER BY id DESC LIMIT ?",
        (1 if conversations else 0, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def mark_interrupted(conn: sqlite3.Connection, clock: Clock = system_clock) -> None:
    """管理画面が止まったときに動いていた依頼は、止まったものとして記録する（起動時に呼ぶ）。"""
    with conn:
        conn.execute(
            "UPDATE ai_runs SET status = 'stopped', finished_at = ?,"
            " error = '管理画面が止まったため、途中で止まりました' WHERE status = 'running'",
            (iso(clock()),),
        )
