"""利用条件への同意（FR-27、compliance.md「公開配布とアプリ」）。

公開配布では、メールやフォームを送るのは利用者自身で、特定電子メール法の「送信者」は利用者になる。
初回に利用条件を示し、同意するまで本番の送信をしない。同意の日時と版を記録する。
同意は人が管理画面で行う（AI のコマンドからは同意できない）。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

from salesai.clock import Clock, iso, system_clock
from salesai.errors import StateError

#: 利用条件の版。中身を変えたら上げる（もう一度同意してもらう）
VERSION = "2026-12-01"

KEY_AT = "terms_agreed_at"
KEY_VERSION = "terms_version"


def _get(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return str(row[0]) if row else ""


def agreed(conn: sqlite3.Connection) -> bool:
    """今の版の利用条件に同意しているか。"""
    return _get(conn, KEY_VERSION) == VERSION and bool(_get(conn, KEY_AT))


def agreed_at(conn: sqlite3.Connection) -> str:
    return _get(conn, KEY_AT) if agreed(conn) else ""


def agree(conn: sqlite3.Connection, clock: Clock = system_clock) -> str:
    """同意を記録する（管理画面から人が押したときだけ呼ぶ）。"""
    now: datetime = clock()
    at = iso(now)
    with conn:
        for key, value in ((KEY_AT, at), (KEY_VERSION, VERSION)):
            conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
        conn.execute(
            "INSERT INTO audit_log(actor, action, target, detail, created_at)"
            " VALUES ('user', 'terms.agree', ?, '', ?)",
            (VERSION, at),
        )
    return at


def require(conn: sqlite3.Connection) -> None:
    """本番の送信の前に呼ぶ。同意していなければ送らない。"""
    if not agreed(conn):
        raise StateError(
            "terms_not_agreed",
            "利用条件に同意していないため、送信できません",
            hint="管理画面を開くと利用条件が表示されます。読んで同意してから、もう一度送信してください",
        )
