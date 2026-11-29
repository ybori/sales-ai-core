"""定期実行（routine）のオン・オフと記録。

定期実行そのものは、AI ツールの定期実行機能が「毎日の営業作業をして」などを AI に頼むことで動く。
営業AI 側で持つのは次のことだけ:

- オン・オフ（管理画面のスイッチ）。オフなら `start` が「動かない」と返し、AI は何もせずに終わる
- 実行ごとの記録（開始・終了・状態・要約）。管理画面と診断で「動いているか」を確かめるため
- AI ツールに何を登録したか（セットアップのときに AI が記録する）

要約には件数や止まった理由だけを書き、宛先・本文・パスワードは書かない。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

from salesai import settings as settings_mod
from salesai.clock import iso, parse_iso, system_clock
from salesai.db import audit
from salesai.errors import NotFoundError, StateError, ValidationError

KINDS = ("daily", "night", "morning", "weekly", "monthly")
KIND_LABELS = {
    "daily": "毎日",
    "night": "夜の作業",
    "morning": "朝の送信",
    "weekly": "毎週",
    "monthly": "毎月",
}
STATUS_LABELS = {
    "running": "実行中",
    "done": "完了",
    "skipped": "オフのため何もせず終了",
    "stopped": "途中で停止",
}
#: これより長く「実行中」のままの記録は、途中で止まったものとして扱う
STALE_AFTER = timedelta(hours=12)
#: 毎日の定期実行が、これより長く完了していなければ診断で注意を出す
OVERDUE_AFTER = timedelta(days=2)
SUMMARY_MAX = 2000
STALE_SUMMARY = "終わりの記録がないまま時間が過ぎたため、途中で止まったものとして扱いました"


def _check_kind(kind: str) -> str:
    if kind not in KINDS:
        raise ValidationError("invalid_kind", f"種類は {', '.join(KINDS)} のどれかです")
    return kind


def enabled(conn: sqlite3.Connection) -> bool:
    return settings_mod.get(conn, "routine_enabled") == "1"


def set_enabled(conn: sqlite3.Connection, on: bool, actor: str = "user") -> None:
    settings_mod.set_value(conn, "routine_enabled", "1" if on else "0", actor=actor)


def register(
    conn: sqlite3.Connection, schedule: str, now: datetime | None = None, actor: str = "ai"
) -> dict[str, str]:
    """AI ツールの定期実行機能に登録した内容を記録する（例「毎日 9:00 に毎日の営業作業」）。"""
    schedule = " ".join(schedule.split())
    if not schedule:
        raise ValidationError(
            "schedule_required",
            "登録した内容を書いてください",
            hint='例: --schedule "毎日 9:00 に毎日の営業作業、毎週月曜 9:30 に週次の振り返り"',
        )
    if len(schedule) > 200:
        raise ValidationError("too_long", "登録した内容は200文字以内にしてください")
    stamp = iso(now or system_clock())
    settings_mod.set_value(conn, "routine_schedule", schedule, actor=actor)
    settings_mod.set_value(conn, "routine_registered_at", stamp, actor=actor)
    return {"schedule": schedule, "registered_at": stamp}


def start(
    conn: sqlite3.Connection, kind: str = "daily", now: datetime | None = None
) -> dict[str, Any]:
    """定期実行の始まりに呼ぶ。動いてよいか（オン・オフ、重複）を返し、記録を作る。"""
    _check_kind(kind)
    now = now or system_clock()
    stamp = iso(now)
    if not enabled(conn):
        cur = conn.execute(
            "INSERT INTO routine_runs(kind, started_at, finished_at, status, summary)"
            " VALUES (?, ?, ?, 'skipped', ?)",
            (kind, stamp, stamp, "管理画面で定期実行がオフになっていたため、何もせずに終了"),
        )
        return {
            "run": False,
            "run_id": cur.lastrowid,
            "message": "定期実行はオフです。何もせずに終わってください",
        }
    _close_stale(conn, now)
    busy = conn.execute(
        "SELECT id FROM routine_runs WHERE kind = ? AND status = 'running'", (kind,)
    ).fetchone()
    if busy is not None:
        return {
            "run": False,
            "run_id": int(busy["id"]),
            "message": (
                "同じ種類の定期実行が動いています。重ならないよう、何もせずに終わってください"
            ),
        }
    cur = conn.execute(
        "INSERT INTO routine_runs(kind, started_at, status) VALUES (?, ?, 'running')",
        (kind, stamp),
    )
    audit(conn, "ai", "routine.start", kind, now=now)
    return {"run": True, "run_id": cur.lastrowid, "message": "定期実行を始めます"}


def finish(
    conn: sqlite3.Connection,
    run_id: int,
    status: str = "done",
    summary: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """定期実行の終わりに呼ぶ。状態（done / stopped）と要約を記録する。"""
    if status not in ("done", "stopped"):
        raise ValidationError("invalid_status", "状態は done か stopped です")
    row = conn.execute("SELECT * FROM routine_runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise NotFoundError("run_not_found", f"定期実行の記録 id={run_id} はありません")
    if row["status"] != "running":
        raise StateError(
            "run_not_running",
            f"定期実行の記録 id={run_id} は終わっています（{STATUS_LABELS[row['status']]}）",
        )
    now = now or system_clock()
    conn.execute(
        "UPDATE routine_runs SET finished_at = ?, status = ?, summary = ? WHERE id = ?",
        (iso(now), status, summary.strip()[:SUMMARY_MAX], run_id),
    )
    audit(conn, "ai", "routine.finish", str(run_id), status, now=now)
    return {"run_id": run_id, "status": status}


def _close_stale(conn: sqlite3.Connection, now: datetime) -> None:
    """長く「実行中」のままの記録を、途中で止まったものとして閉じる。"""
    for row in conn.execute("SELECT id, started_at FROM routine_runs WHERE status = 'running'"):
        if now - parse_iso(row["started_at"]) > STALE_AFTER:
            conn.execute(
                "UPDATE routine_runs SET status = 'stopped', finished_at = ?, summary = ?"
                " WHERE id = ?",
                (iso(now), STALE_SUMMARY, row["id"]),
            )


def status(
    conn: sqlite3.Connection, now: datetime | None = None, limit: int = 10
) -> dict[str, Any]:
    """オン・オフ、登録した内容、最近の記録。"""
    now = now or system_clock()
    _close_stale(conn, now)
    runs = [
        {
            **dict(r),
            "kind_label": KIND_LABELS[r["kind"]],
            "status_label": STATUS_LABELS[r["status"]],
        }
        for r in conn.execute(
            "SELECT * FROM routine_runs ORDER BY started_at DESC, id DESC LIMIT ?", (limit,)
        )
    ]
    last_daily = conn.execute(
        "SELECT finished_at FROM routine_runs WHERE kind IN ('daily', 'night') AND status = 'done'"
        " ORDER BY finished_at DESC LIMIT 1"
    ).fetchone()
    last_done = last_daily["finished_at"] if last_daily else None
    schedule = settings_mod.get(conn, "routine_schedule")
    registered_at = settings_mod.get(conn, "routine_registered_at")
    # 最後に完了した日（まだ一度も完了していなければ、登録した日）から日が空いていれば注意
    since = last_done or registered_at
    overdue = bool(schedule and since and enabled(conn)) and now - parse_iso(since) > OVERDUE_AFTER
    return {
        "auto_update": settings_mod.get(conn, "auto_update") == "1",
        "enabled": enabled(conn),
        "registered": bool(schedule),
        "schedule": schedule,
        "registered_at": registered_at,
        "last_daily_done": last_done,
        "overdue": overdue,
        "runs": runs,
    }
