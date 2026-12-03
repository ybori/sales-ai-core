"""アプリの定期実行（#42・#43、FR-17、T-26）。"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import sys
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from salesai import airun, aitools, routine, scheduler, settings
from salesai.paths import Paths
from salesai.web.server import create_app

JST = ZoneInfo("Asia/Tokyo")
FAKE = Path(__file__).parent / "fake" / "fake_ai.py"
CFG = {
    "routine_enabled": "1",
    "schedule_night": "02:00",
    "schedule_morning": "09:30",
    "auto_send": "0",
}


def at(y: int, m: int, d: int, hh: int, mm: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=JST)


def done_all(day: date) -> dict[str, str]:
    return {j: scheduler.period_key(j, day) for j in scheduler.JOBS}


def test_t26_night_runs_after_its_time_once_a_day() -> None:
    wed = date(2026, 12, 2)  # 水曜
    last = done_all(date(2026, 12, 1))
    last["weekly"] = scheduler.period_key("weekly", wed)
    last["monthly"] = scheduler.period_key("monthly", wed)
    assert scheduler.due_jobs(at(2026, 12, 2, 1, 59), CFG, last) == []
    assert scheduler.due_jobs(at(2026, 12, 2, 2, 0), CFG, last) == ["night"]
    # 止まっていた日は、次に動いたときに1回だけ
    assert scheduler.due_jobs(at(2026, 12, 2, 15, 0), CFG, last) == ["night"]
    last["night"] = scheduler.period_key("night", wed)
    assert scheduler.due_jobs(at(2026, 12, 2, 23, 0), CFG, last) == []


def test_morning_only_in_auto_send_mode() -> None:
    day = date(2026, 12, 2)
    last = done_all(day)
    last["morning"] = ""
    assert scheduler.due_jobs(at(2026, 12, 2, 10), CFG, last) == []
    auto = {**CFG, "auto_send": "1"}
    assert scheduler.due_jobs(at(2026, 12, 2, 9, 29), auto, last) == []
    assert scheduler.due_jobs(at(2026, 12, 2, 9, 30), auto, last) == ["morning"]
    assert scheduler.due_jobs(at(2026, 12, 2, 9, 30), {**auto, "routine_enabled": "0"}, last) == []


def test_weekly_and_monthly_catch_up_within_their_period() -> None:
    mon = date(2026, 11, 30)
    last = done_all(date(2026, 11, 29))
    last["monthly"] = scheduler.period_key("monthly", mon)
    # 月曜の夜の時刻より前は、まだ
    assert "weekly" not in scheduler.due_jobs(at(2026, 11, 30, 1), CFG, last)
    assert "weekly" in scheduler.due_jobs(at(2026, 11, 30, 2), CFG, last)
    # 月曜に止まっていても、その週のうちに1回
    assert "weekly" in scheduler.due_jobs(at(2026, 12, 3, 12), CFG, last)
    assert "monthly" not in scheduler.due_jobs(at(2026, 12, 1, 1), CFG, last)
    assert "monthly" in scheduler.due_jobs(at(2026, 12, 1, 2), CFG, last)
    assert scheduler.period_key("weekly", mon) == "2026-W49"
    assert scheduler.period_key("monthly", mon) == "2026-11"


class Spy:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def update(self, home: Path) -> str:
        self.calls.append("update")
        return "最新版です"

    def sync(self, conn: sqlite3.Connection) -> Any:
        self.calls.append("replies")

        from types import SimpleNamespace

        return SimpleNamespace(counts={"reply": 1, "unsubscribe": 0, "bounce": 0}, errors=[])

    def send(self, conn: sqlite3.Connection, clock: Any = None) -> Any:
        self.calls.append("send")

        class Rep:
            dry_run = True

            def summary(self) -> dict[str, Any]:
                return {"results": {"sent": 2, "skipped": 1}}

        return Rep()

    @contextlib.contextmanager
    def awake(self) -> Iterator[None]:
        self.calls.append("awake")
        yield
        self.calls.append("asleep")


@pytest.fixture
def fake_ai(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for tool in aitools.TOOLS:
        monkeypatch.setenv(
            aitools.CMD_ENV.format(tool.upper()), json.dumps([sys.executable, str(FAKE)])
        )
    monkeypatch.setenv("FAKE_AI_LOG", str(tmp_path / "ai.log"))


def test_tick_runs_night_then_morning_once(
    home: Paths, conn: sqlite3.Connection, fake_ai: None
) -> None:
    settings.set_value(conn, "ai_tool", "codex")
    settings.set_value(conn, "auto_send", "1")
    now = datetime(2026, 12, 2, 1, 0, tzinfo=UTC)  # 10:00 JST（夜の時刻を過ぎ、朝の時刻も過ぎた）
    spy = Spy()
    runner = airun.Runner(home.db, home.home, lambda: now)
    sched = scheduler.Scheduler(
        home,
        runner,
        lambda: now,
        update=spy.update,
        sync_replies=spy.sync,
        send=spy.send,
        awake=spy.awake,
    )
    # 週次・月次は済んだことにする
    for job in ("weekly", "monthly"):
        sched._put(conn, f"sched_last_{job}", scheduler.period_key(job, date(2026, 12, 2)))
    assert sched.tick() == ["night", "morning"]
    assert spy.calls == ["awake", "update", "replies", "asleep", "awake", "send", "asleep"]
    logs = sched.logs(conn)
    assert logs["night"]["status"] == "done" and "返信 1" in logs["night"]["replies"]
    assert logs["night"]["update"] == "最新版です"
    assert logs["morning"]["message"] == "送信 2 通・送らない 1 件・失敗 0 件（試験モード）"
    run = airun.get_run(conn, logs["night"]["run_id"])
    assert run is not None and run["task"] == "night"
    # 同じ日にもう一度は行わない
    assert sched.tick() == []
    assert sched.next_times(conn)["night"] == "12月03日 02:00"


def test_night_without_ai_or_terms(
    home: Paths, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    from salesai import terms

    monkeypatch.setattr(terms, "agreed", lambda c: False)
    settings.set_value(conn, "auto_send", "1")
    settings.set_value(conn, "auto_update", "0")
    now = datetime(2026, 12, 2, 1, 0, tzinfo=UTC)
    spy = Spy()
    sched = scheduler.Scheduler(
        home,
        airun.Runner(home.db, home.home),
        lambda: now,
        update=spy.update,
        sync_replies=spy.sync,
        send=spy.send,
        awake=spy.awake,
    )
    sched.tick()
    logs = sched.logs(conn)
    assert (
        logs["night"]["status"] == "skipped"
        and "AI ツールに接続していない" in logs["night"]["message"]
    )
    assert "update" not in spy.calls and "send" not in spy.calls
    assert "利用条件" in logs["morning"]["message"]


def test_failure_in_one_job_does_not_stop_others(home: Paths, conn: sqlite3.Connection) -> None:
    now = datetime(2026, 12, 2, 1, 0, tzinfo=UTC)
    spy = Spy()

    def broken(c: sqlite3.Connection) -> Any:
        raise RuntimeError("imap down")

    settings.set_value(conn, "auto_send", "1")
    sched = scheduler.Scheduler(
        home,
        airun.Runner(home.db, home.home),
        lambda: now,
        update=spy.update,
        sync_replies=broken,
        send=spy.send,
        awake=spy.awake,
    )
    jobs = sched.tick()
    assert "night" in jobs and "morning" in jobs
    logs = sched.logs(conn)
    assert logs["night"]["status"] == "failed" and "imap down" in logs["night"]["message"]
    assert logs["morning"]["status"] == "done"


def test_routine_accepts_night_and_morning(conn: sqlite3.Connection) -> None:
    out = routine.start(conn, kind="night")
    assert out["run"] is True
    routine.finish(conn, out["run_id"], "done", "夜の作業を終えました")
    st = routine.status(conn)
    assert st["last_daily_done"] and st["runs"][0]["kind_label"] == "夜の作業"


def test_schedule_times_on_home(home: Paths, conn: sqlite3.Connection) -> None:
    from salesai import accounts

    from .conftest import set_sender

    set_sender(conn)
    accounts.add_account(
        conn,
        address="me@sender.example",
        password="pw",
        host="smtp.example.jp",
        port=587,
        security="starttls",
    )
    client = TestClient(create_app(home, token="t"))
    page = client.get("/home")
    assert "毎晩の準備" in page.text and "02:00" in page.text
    ok = client.post(
        "/schedule",
        data={"schedule_night": "01:30", "schedule_morning": "10:00", "csrf_token": "t"},
        follow_redirects=False,
    )
    assert "msg=" in ok.headers["location"] and settings.get(conn, "schedule_night") == "01:30"
    bad = client.post(
        "/schedule",
        data={"schedule_night": "25:00", "schedule_morning": "10:00", "csrf_token": "t"},
        follow_redirects=False,
    )
    assert "error=" in bad.headers["location"]


def test_keep_awake_is_safe() -> None:
    with scheduler.keep_awake():
        pass


class _StopsRoutine:
    """AI ツールは正常に終わるが、手順の途中で routine finish --status stopped を記録した。"""

    running = False

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def wait(self, timeout: float) -> None:
        pass

    def stop(self) -> None:
        pass

    def start(self, tool: str, task: str, screen: str = "") -> int:
        out = routine.start(self.conn, kind=task)
        routine.finish(self.conn, out["run_id"], "stopped", "診断で止めました")
        return 1


def test_night_shows_routine_stopped_by_ai(
    home: Paths, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 前の晩の「途中で停止」は、この晩の結果に混ぜない
    old = routine.start(conn, kind="night")
    routine.finish(conn, old["run_id"], "stopped", "前の晩")
    monkeypatch.setattr(airun, "get_run", lambda c, rid: {"status": "done"})
    settings.set_value(conn, "ai_tool", "codex")
    settings.set_value(conn, "auto_update", "0")
    now = datetime(2026, 12, 2, 1, 0, tzinfo=UTC)
    spy = Spy()
    sched = scheduler.Scheduler(
        home,
        _StopsRoutine(conn),  # type: ignore[arg-type]
        lambda: now,
        update=spy.update,
        sync_replies=spy.sync,
        send=spy.send,
        awake=spy.awake,
    )
    sched._put(conn, "sched_last_morning", scheduler.period_key("morning", date(2026, 12, 2)))
    for job in ("weekly", "monthly"):
        sched._put(conn, f"sched_last_{job}", scheduler.period_key(job, date(2026, 12, 2)))
    assert sched.tick() == ["night"]
    log = sched.logs(conn)["night"]
    assert log["status"] == "stopped" and log["routine_stopped"]
    assert log["message"] == "途中で止まりました：診断で止めました"
    settings.set_value(conn, "routine_enabled", "1")
    page = TestClient(create_app(home, token="t")).get("/home")
    assert "AI が手順の途中で止めました" in page.text and "診断で止めました" in page.text


def test_night_done_when_routine_finished(home: Paths, conn: sqlite3.Connection) -> None:
    before = scheduler._last_routine_id(conn)
    out = routine.start(conn, kind="night")
    routine.finish(conn, out["run_id"], "done", "下書き 3 件")
    assert scheduler._stopped_routine(conn, "night", before) is None
    assert scheduler._stopped_routine(conn, "weekly", before) is None


def _update_script(home: Paths, body: str) -> None:
    (home.home / "scripts").mkdir(exist_ok=True)
    (home.home / "scripts" / "auto_update.py").write_text(body, encoding="utf-8")


def test_update_result_is_read_as_utf8_on_every_os(home: Paths) -> None:
    """Windows では子の Python の出力が cp932 になる。UTF-8 にそろえて読む（文字化けしない）。"""
    _update_script(
        home,
        "import json, os, sys\n"
        "msg = '最新版です' if os.environ.get('PYTHONUTF8') == '1' else '設定なし'\n"
        "print(json.dumps({'message': msg + sys.stdout.encoding}, ensure_ascii=False))\n",
    )
    assert scheduler.run_auto_update(home.home).startswith("最新版です")


def test_garbled_update_results_are_not_shown(home: Paths, conn: sqlite3.Connection) -> None:
    """前の版で文字化けしたまま残った記録も、画面には出さない。"""
    _update_script(home, 'print(\'{"message": "\\ufffd\\ufffdV"}\')\n')
    assert scheduler.run_auto_update(home.home) == scheduler.UNREADABLE_UPDATE
    conn.execute(
        "INSERT INTO settings(key, value) VALUES ('sched_log_night', ?)",
        (json.dumps({"status": "done", "update": "�ÕV�"}),),
    )
    sched = scheduler.Scheduler(home, airun.Runner(home.db, home.home))
    assert sched.logs(conn)["night"]["update"] == scheduler.UNREADABLE_UPDATE
    assert sched.logs(conn)["night"]["status"] == "done"


def test_command_output_in_the_pc_encoding_is_readable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows の PowerShell などが日本語の文字コード（cp932）で出した行も、化けずに読む。"""
    from salesai import procjob

    assert procjob.decode_line("入れました\n".encode()) == "入れました\n"
    monkeypatch.setattr(procjob.locale, "getpreferredencoding", lambda do_setlocale=True: "cp932")
    assert procjob.decode_line("ダウンロード中".encode("cp932")) == "ダウンロード中"
