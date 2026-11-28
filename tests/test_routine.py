"""定期実行のオン・オフと記録（routine.py、salesai routine、管理画面のスイッチ）。"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from salesai import routine
from salesai.errors import NotFoundError, StateError, ValidationError

T0 = datetime(2026, 11, 30, 0, 0, tzinfo=UTC)


def test_start_and_finish_records_a_run(conn: sqlite3.Connection) -> None:
    out = routine.start(conn, "daily", now=T0)
    assert out["run"] is True
    # 同じ種類が動いている間は、重ねて動かない
    again = routine.start(conn, "daily", now=T0 + timedelta(minutes=5))
    assert again["run"] is False and again["run_id"] == out["run_id"]
    # 種類が違えば動く
    assert routine.start(conn, "weekly", now=T0)["run"] is True
    routine.finish(
        conn, out["run_id"], "done", "登録 12 件、送信対象 8 件", now=T0 + timedelta(hours=1)
    )
    st = routine.status(conn, now=T0 + timedelta(hours=2))
    daily = next(r for r in st["runs"] if r["kind"] == "daily")
    assert daily["status"] == "done" and daily["summary"] == "登録 12 件、送信対象 8 件"
    assert daily["status_label"] == "完了" and daily["kind_label"] == "毎日"
    assert st["last_daily_done"] is not None
    with pytest.raises(StateError):
        routine.finish(conn, out["run_id"])  # 終わった記録はもう閉じられない
    with pytest.raises(NotFoundError):
        routine.finish(conn, 999)
    with pytest.raises(ValidationError):
        routine.finish(conn, out["run_id"], "bogus")
    with pytest.raises(ValidationError):
        routine.start(conn, "hourly")


def test_off_switch_makes_runs_do_nothing(conn: sqlite3.Connection) -> None:
    routine.set_enabled(conn, False)
    out = routine.start(conn, "daily", now=T0)
    assert out["run"] is False and "オフ" in out["message"]
    assert routine.status(conn, now=T0)["runs"][0]["status"] == "skipped"
    routine.set_enabled(conn, True)
    assert routine.start(conn, "daily", now=T0)["run"] is True


def test_stale_running_is_closed_as_stopped(conn: sqlite3.Connection) -> None:
    first = routine.start(conn, "daily", now=T0)
    later = T0 + routine.STALE_AFTER + timedelta(minutes=1)
    assert routine.start(conn, "daily", now=later)["run"] is True
    rows = {r["id"]: r for r in routine.status(conn, now=later)["runs"]}
    assert rows[first["run_id"]]["status"] == "stopped"


def test_register_and_overdue(conn: sqlite3.Connection) -> None:
    st = routine.status(conn, now=T0)
    assert st["registered"] is False and st["overdue"] is False
    with pytest.raises(ValidationError):
        routine.register(conn, "   ")
    with pytest.raises(ValidationError):
        routine.register(conn, "x" * 201)
    routine.register(conn, "毎日  9:00 に毎日の営業作業", now=T0)
    st = routine.status(conn, now=T0 + timedelta(days=1))
    assert st["registered"] and st["schedule"] == "毎日 9:00 に毎日の営業作業"
    assert st["overdue"] is False  # 登録したばかり
    assert routine.status(conn, now=T0 + timedelta(days=3))["overdue"] is True
    run = routine.start(conn, "daily", now=T0 + timedelta(days=3))
    routine.finish(conn, run["run_id"], now=T0 + timedelta(days=3, hours=1))
    assert routine.status(conn, now=T0 + timedelta(days=4))["overdue"] is False
    routine.set_enabled(conn, False)  # オフなら注意しない
    assert routine.status(conn, now=T0 + timedelta(days=30))["overdue"] is False
