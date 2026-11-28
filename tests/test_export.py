"""ログ書き出し（イシュー #29）。T-15：宛先・本文・パスワードが含まれない。"""

from __future__ import annotations

import json
import sqlite3

from salesai import accounts, export, sender
from salesai.paths import Paths
from tests.conftest import FakeClock, add_approved_draft, set_sender

SECRET = "super-secret-app-pass-xyz"


def test_t15_export_has_no_password_recipient_or_body(
    conn: sqlite3.Connection, home: Paths, clock: FakeClock
) -> None:
    from datetime import UTC, datetime

    set_sender(conn)
    accounts.add_account(
        conn,
        address="me@sender.example",
        password=SECRET,
        kind="smtp",
        host="127.0.0.1",
        port=1,
        security="plain",
        now=datetime(2026, 1, 1, tzinfo=UTC),
    )
    add_approved_draft(conn, 1)
    add_approved_draft(conn, 2)
    sender.run(conn, dry_run=True, clock=clock, sleep=clock.sleep)
    # エラー文に宛先が混ざっても伏せられる
    conn.execute("UPDATE sends SET error = 'failed for info@company2.example.jp' WHERE id = 2")
    path = export.write(conn, home.exports)
    text = path.read_text(encoding="utf-8")
    data = json.loads(text)
    assert data["counts"]["sends"] == 2 and data["sends_by_result"] == {"sent": 2}
    for forbidden in (
        SECRET,
        "info@company1.example.jp",
        "info@company2.example.jp",
        "本文1です。",
        "件名1",
        "me@sender.example",
        "東京都千代田区1-1-1",
        "company1.example.jp",
    ):
        assert forbidden not in text, forbidden
    assert data["settings"]["sender_name"] == "(設定済み)"
    assert data["settings"]["daily_cap_total"] == "100"


def test_mask() -> None:
    assert export.mask("to a@b.jp at https://x.jp/p") == "to <email> at <url>"
