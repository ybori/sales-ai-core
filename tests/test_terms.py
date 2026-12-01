"""利用条件への同意（#36、FR-27）。"""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from salesai import sender, terms
from salesai.errors import StateError
from salesai.paths import Paths
from salesai.web.server import create_app

from .conftest import WEEKDAY_MORNING

pytestmark = pytest.mark.real_terms


def test_agree_records_time_version_and_audit(conn: sqlite3.Connection) -> None:
    assert not terms.agreed(conn) and terms.agreed_at(conn) == ""
    with pytest.raises(StateError) as e:
        terms.require(conn)
    assert e.value.code == "terms_not_agreed"
    at = terms.agree(conn, lambda: WEEKDAY_MORNING)
    assert terms.agreed(conn) and terms.agreed_at(conn) == at
    terms.require(conn)
    row = conn.execute(
        "SELECT actor, target FROM audit_log WHERE action = 'terms.agree'"
    ).fetchone()
    assert tuple(row) == ("user", terms.VERSION)
    # 版が変わったら、もう一度同意してもらう
    conn.execute("UPDATE settings SET value = 'old' WHERE key = ?", (terms.KEY_VERSION,))
    assert not terms.agreed(conn)


def test_real_send_needs_agreement_but_trial_does_not(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE settings SET value = '0' WHERE key = 'test_mode'")
    if conn.execute("SELECT COUNT(*) FROM settings WHERE key = 'test_mode'").fetchone()[0] == 0:
        conn.execute("INSERT INTO settings(key, value) VALUES ('test_mode', '0')")
    with pytest.raises(StateError):
        sender.run(conn, clock=lambda: WEEKDAY_MORNING)
    sender.run(conn, preview=True, clock=lambda: WEEKDAY_MORNING)
    sender.run(conn, dry_run=True, clock=lambda: WEEKDAY_MORNING)
    terms.agree(conn)
    sender.run(conn, clock=lambda: WEEKDAY_MORNING)


def test_admin_ui_shows_terms_until_agreed(home: Paths, conn: sqlite3.Connection) -> None:
    client = TestClient(create_app(home, token="t"))
    r = client.get("/queue", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/terms"
    page = client.get("/terms")
    assert "同意して始める" in page.text
    # 先に読んでほしいこと・メールサービスの規約・責任の範囲（故意または重大な過失を除く）
    for phrase in ("メールの送り主は、あなたです", "メールサービスの規約", "故意または重大な過失"):
        assert phrase in page.text, phrase
    # htmx の部分更新と静的ファイルは止めない
    assert client.get("/static/app.css").status_code == 200
    assert client.post("/terms", data={"ok": "1"}, follow_redirects=False).status_code == 403
    r = client.post("/terms", data={"ok": "1", "csrf_token": "t"}, follow_redirects=False)
    assert r.status_code == 303
    assert client.get("/queue", follow_redirects=False).headers.get("location") != "/terms"
    assert client.get("/terms").text.count("同意して始める") == 0
    assert terms.agreed(conn)


def test_cli_cannot_agree() -> None:
    from salesai import cli

    with pytest.raises(SystemExit):
        cli.main(["terms", "agree"])
