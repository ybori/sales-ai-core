"""アプリの定期実行（FR-17、開発ドキュメント 3.12、T-26）。

アプリから起動した管理画面（SALESAI_APP=1）の中で、時刻を見て次を行う:

- 夜（既定 2:00）：自動更新 → 返信の確認 → AI にリスト集めと文面作りを頼む。夜は送信しない
- 朝（既定 9:30）：自動送信モードのときだけ、承認済みを固定ルールに従って送る（AI は使わない）
- 毎週（月曜の夜から）・毎月（1日の夜から）：AI に振り返り・集計を頼む

PC が止まっていて時刻を過ぎたときは、次に動いたときに1回だけ行う。
夜の作業のあいだは、OS にスリープを止めるよう頼む。返信の確認と送信はパスワードが要るので、
AI に頼まず営業AI が自分で行う。
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from salesai import airun, db, replies, sender, terms
from salesai import settings as settings_mod
from salesai.clock import Clock, iso, system_clock
from salesai.paths import Paths

JOBS = ("night", "morning", "weekly", "monthly")
JOB_LABELS = {
    "night": "夜の作業",
    "morning": "朝の送信",
    "weekly": "週次の振り返り",
    "monthly": "月次の集計",
}
#: AI に頼んだ作業を待つ上限
AI_TIMEOUT = 4 * 60 * 60
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _time(value: str, fallback: str) -> time:
    m = _TIME_RE.match(value) or _TIME_RE.match(fallback)
    assert m is not None  # noqa: S101
    return time(int(m.group(1)), int(m.group(2)))


def period_key(job: str, day: date) -> str:
    """同じ作業を2回しないための区切り（夜・朝は日、毎週は週、毎月は月）。"""
    if job == "weekly":
        y, w, _ = day.isocalendar()
        return f"{y}-W{w:02d}"
    if job == "monthly":
        return f"{day.year}-{day.month:02d}"
    return day.isoformat()


def due_jobs(now_local: datetime, cfg: dict[str, str], last: dict[str, str]) -> list[str]:
    """いま行うべき作業（T-26）。時刻を過ぎていて、その区切りでまだ行っていないもの。"""
    if cfg.get("routine_enabled", "1") != "1":
        return []
    today = now_local.date()
    night = _time(cfg.get("schedule_night", ""), "02:00")
    morning = _time(cfg.get("schedule_morning", ""), "09:30")
    now_t = now_local.time()
    out = []
    if now_t >= night and last.get("night") != period_key("night", today):
        out.append("night")
    if (
        cfg.get("auto_send") == "1"
        and now_t >= morning
        and last.get("morning") != period_key("morning", today)
    ):
        out.append("morning")
    # 毎週・毎月は、その週（月）の最初の夜の時刻を過ぎたら、まだなら1回
    week_start = today - timedelta(days=today.weekday())
    if (today > week_start or now_t >= night) and last.get("weekly") != period_key("weekly", today):
        out.append("weekly")
    if (today.day > 1 or now_t >= night) and last.get("monthly") != period_key("monthly", today):
        out.append("monthly")
    return out


def _last_routine_id(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM routine_runs").fetchone()
    return int(row[0])


def _stopped_routine(conn: sqlite3.Connection, kind: str, after_id: int) -> str | None:
    """この AI の作業で記録された定期実行が「途中で停止」なら、その要約を返す。"""
    row = conn.execute(
        "SELECT status, summary FROM routine_runs WHERE kind = ? AND id > ?"
        " ORDER BY id DESC LIMIT 1",
        (kind, after_id),
    ).fetchone()
    if row is None or row[0] != "stopped":
        return None
    return str(row[1] or "")


@contextlib.contextmanager
def keep_awake() -> Iterator[None]:
    """作業のあいだ、OS にスリープを止めるよう頼む（終わったら元に戻す）。"""
    proc: subprocess.Popen[bytes] | None = None
    if sys.platform == "darwin":
        with contextlib.suppress(OSError):
            proc = subprocess.Popen(
                ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    elif sys.platform == "win32":
        import ctypes

        es_continuous, es_system_required = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(es_continuous | es_system_required)
    try:
        yield
    finally:
        if proc is not None:
            proc.terminate()
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)


def run_auto_update(home: Path) -> str:
    """本体の自動更新（scripts/auto_update.py）。結果の一言を返す。"""
    script = home / "scripts" / "auto_update.py"
    if not script.exists():
        return "自動更新の仕組みが見つかりません"
    try:
        res = subprocess.run(
            [sys.executable, str(script)],
            cwd=home,
            # Windows では、子の Python の出力が既定で cp932 になる。UTF-8 にそろえる
            env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=1800,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"自動更新を確かめられませんでした（{type(e).__name__}）"
    for line in reversed(res.stdout.strip().splitlines()):
        with contextlib.suppress(json.JSONDecodeError):
            data = json.loads(line)
            if isinstance(data, dict):
                return readable(str(data.get("message", "")))
    return UNREADABLE_UPDATE


#: 結果の文が読めなかったとき（文字化けしていたときも）
UNREADABLE_UPDATE = "自動更新の結果を読めませんでした"


def readable(text: str) -> str:
    """文字化けした文（読めない文字が混じる）は、画面に出さずに決まった文にする。"""
    return UNREADABLE_UPDATE if "\ufffd" in text else text


class Scheduler:
    """時刻を見て作業を行う。記録は設定（sched_last_* と sched_log_*）に残す。"""

    def __init__(
        self,
        paths: Paths,
        runner: airun.Runner,
        clock: Clock = system_clock,
        *,
        update: Callable[[Path], str] = run_auto_update,
        sync_replies: Callable[[sqlite3.Connection], Any] = replies.sync,
        send: Callable[..., Any] = sender.run,
        awake: Callable[[], contextlib.AbstractContextManager[None]] = keep_awake,
    ) -> None:
        self.paths = paths
        self.runner = runner
        self.clock = clock
        self.update = update
        self.sync_replies = sync_replies
        self.send = send
        self.awake = awake
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.busy = ""

    # ---- 記録 --------------------------------------------------------------------------

    @staticmethod
    def _raw(conn: sqlite3.Connection, key: str) -> str:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return str(row[0]) if row else ""

    @staticmethod
    def _put(conn: sqlite3.Connection, key: str, value: str) -> None:
        with conn:
            conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def last(self, conn: sqlite3.Connection) -> dict[str, str]:
        return {job: self._raw(conn, f"sched_last_{job}") for job in JOBS}

    def logs(self, conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for job in JOBS:
            raw = self._raw(conn, f"sched_log_{job}")
            with contextlib.suppress(json.JSONDecodeError):
                if raw:
                    log = json.loads(raw)
                    if isinstance(log, dict):
                        # 前の版で文字化けしたまま残った記録も、画面には出さない
                        out[job] = {
                            k: readable(v) if isinstance(v, str) else v for k, v in log.items()
                        }
        return out

    def _local_now(self, conn: sqlite3.Connection) -> datetime:
        return self.clock().astimezone(ZoneInfo(settings_mod.get(conn, "timezone")))

    # ---- 実行 --------------------------------------------------------------------------

    def tick(self) -> list[str]:
        """いま行うべき作業を順に行い、行った作業の名前を返す。"""
        conn = db.open_db(self.paths.db)
        try:
            now = self._local_now(conn)
            jobs = due_jobs(now, settings_mod.get_all(conn), self.last(conn))
            for job in jobs:
                # 先に「行った」と記録する（途中で落ちても、同じ区切りで繰り返さない）
                self._put(conn, f"sched_last_{job}", period_key(job, now.date()))
            for job in jobs:
                self.busy = job
                try:
                    log = getattr(self, f"_{job}")(conn)
                except Exception as e:  # 1つの作業の失敗で、ほかの作業を止めない
                    log = {"status": "failed", "message": f"{type(e).__name__}: {str(e)[:200]}"}
                finally:
                    self.busy = ""
                log.update({"at": iso(self.clock()), "label": JOB_LABELS[job]})
                self._put(conn, f"sched_log_{job}", json.dumps(log, ensure_ascii=False))
            return jobs
        finally:
            conn.close()

    def _ai(self, conn: sqlite3.Connection, task: str) -> dict[str, Any]:
        tool = settings_mod.get(conn, "ai_tool")
        if not tool:
            return {
                "status": "skipped",
                "message": "AI ツールに接続していないため、頼みませんでした",
            }
        # 人が頼んだ作業が動いていれば、終わるまで待つ
        self.runner.wait(AI_TIMEOUT)
        before = _last_routine_id(conn)
        try:
            run_id = self.runner.start(tool, task, screen=airun.TASKS[task][0])
        except Exception as e:
            return {"status": "failed", "message": str(e)[:200]}
        self.runner.wait(AI_TIMEOUT)
        if self.runner.running:
            self.runner.stop()
        run = airun.get_run(conn, run_id) or {}
        log: dict[str, Any] = {
            "status": run.get("status", "failed"),
            "run_id": run_id,
            "message": run.get("error") or "AI の作業が終わりました",
        }
        # AI が手順の途中で止めたとき（routine finish --status stopped）は、その理由を出す。
        # AI ツール自体は正常に終わるので、ここで見ないと「済み」に見えてしまう
        stopped = _stopped_routine(conn, task, before)
        if stopped is not None and log["status"] == "done":
            log.update(
                status="stopped",
                routine_stopped=True,
                message=f"途中で止まりました：{stopped}" if stopped else "途中で止まりました",
            )
        return log

    def _night(self, conn: sqlite3.Connection) -> dict[str, Any]:
        with self.awake():
            log: dict[str, Any] = {}
            if settings_mod.get(conn, "auto_update") == "1":
                log["update"] = self.update(self.paths.home)
            res = self.sync_replies(conn)
            c = getattr(res, "counts", {})
            log["replies"] = (
                f"返信 {c.get('reply', 0)}・配信停止 {c.get('unsubscribe', 0)}"
                f"・不達 {c.get('bounce', 0)}"
            )
            if getattr(res, "errors", None):
                log["replies_error"] = (
                    "返信を確かめられないアドレスがあります（設定の画面で確かめてください）"
                )
            log.update(self._ai(conn, "night"))
            return log

    def _morning(self, conn: sqlite3.Connection) -> dict[str, Any]:
        if not terms.agreed(conn):
            return {
                "status": "skipped",
                "message": "利用条件に同意していないため、送りませんでした",
            }
        with self.awake():
            report = self.send(conn, clock=self.clock)
        # 件数だけを残す（会社名・宛先は残さない）
        results = report.summary().get("results", {}) if hasattr(report, "summary") else {}
        sent, skipped, failed = (results.get(k, 0) for k in ("sent", "skipped", "failed"))
        mode = "（試験モード）" if getattr(report, "dry_run", False) else ""
        return {
            "status": "done",
            "message": f"送信 {sent} 通・送らない {skipped} 件・失敗 {failed} 件{mode}",
        }

    def _weekly(self, conn: sqlite3.Connection) -> dict[str, Any]:
        return self._ai(conn, "weekly")

    def _monthly(self, conn: sqlite3.Connection) -> dict[str, Any]:
        return self._ai(conn, "monthly")

    # ---- 裏で回す ----------------------------------------------------------------------

    def start(self, interval: float = 30) -> None:
        def loop() -> None:
            while not self._stop.wait(interval):
                with contextlib.suppress(Exception):
                    self.tick()

        self._thread = threading.Thread(target=loop, name="scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def next_times(self, conn: sqlite3.Connection) -> dict[str, str]:
        """画面に出す、次の夜・朝の時刻。"""
        now = self._local_now(conn)
        out = {}
        for job, key in (("night", "schedule_night"), ("morning", "schedule_morning")):
            t = _time(settings_mod.get(conn, key), "02:00" if job == "night" else "09:30")
            when = datetime.combine(now.date(), t, now.tzinfo)
            if when <= now or self.last(conn).get(job) == period_key(job, now.date()):
                when += timedelta(days=1)
            # strftime に日本語を渡すと Windows で落ちるので、数字だけを組み立てる
            out[job] = f"{when.month:02d}月{when.day:02d}日 {when.hour:02d}:{when.minute:02d}"
        return out
