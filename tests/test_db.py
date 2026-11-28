"""DBスキーマと移行（イシュー #3）。T-18。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from salesai import db

TABLES = {
    "leads",
    "drafts",
    "sends",
    "accounts",
    "replies",
    "suppressions",
    "form_maps",
    "strategy_versions",
    "settings",
    "audit_log",
    "schema_migrations",
}


def tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_empty_db_migrates_to_latest(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "x.db")
    applied = db.migrate(conn)
    assert applied == list(range(1, db.latest_version() + 1))
    assert tables(conn) >= TABLES
    assert db.current_version(conn) == db.latest_version()
    assert db.migrate(conn) == []  # 2回目は何もしない


def test_migrations_are_numbered_and_recorded(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "x.db")
    db.migrate(conn)
    rows = conn.execute("SELECT version, name FROM schema_migrations ORDER BY version").fetchall()
    assert [r["version"] for r in rows] == list(range(1, db.latest_version() + 1))
    assert rows[0]["name"] == "0001_initial.sql"


def _fill_v1(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO leads(company, domain, url, source_url, eligibility, created_at, updated_at)"
        " VALUES ('株式会社A', 'a.example.jp', 'https://a.example.jp', 'https://a.example.jp',"
        " 'ok', 't', 't')"
    )
    conn.execute(
        "INSERT INTO drafts(lead_id, channel, subject_ai, subject, body_ai, body_final, status,"
        " strategy_version, created_at, updated_at)"
        " VALUES (1, 'email', 's', 's', 'b', 'b2', 'sent', 1, 't', 't')"
    )
    conn.execute(
        "INSERT INTO sends(draft_id, channel, result, strategy_version, sent_at)"
        " VALUES (1, 'email', 'sent', 1, 't')"
    )
    conn.execute(
        "INSERT INTO suppressions(value, kind, created_at) VALUES ('x@y.jp', 'email', 't')"
    )
    conn.execute("INSERT INTO settings(key, value) VALUES ('sender_name', '山田')")


def test_t18_old_schema_migrates_keeping_data(tmp_path: Path) -> None:
    """過去バージョン（v1）の見本DBを作ってデータを入れ、最新まで移行してもデータが残る。"""
    path = tmp_path / "old.db"
    conn = db.connect(path)
    db.migrate(conn, target=1)
    assert db.current_version(conn) == 1
    _fill_v1(conn)
    conn.close()

    conn = db.open_db(path)
    assert db.current_version(conn) == db.latest_version()
    assert conn.execute("SELECT company FROM leads").fetchone()[0] == "株式会社A"
    assert conn.execute("SELECT body_final FROM drafts").fetchone()[0] == "b2"
    assert conn.execute("SELECT result FROM sends").fetchone()[0] == "sent"
    assert conn.execute("SELECT COUNT(*) FROM suppressions").fetchone()[0] == 1
    assert (
        conn.execute("SELECT value FROM settings WHERE key='sender_name'").fetchone()[0] == "山田"
    )


def test_failed_migration_rolls_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    conn = db.connect(tmp_path / "x.db")
    broken = [(1, "0001_initial.sql", "CREATE TABLE ok_table (id INTEGER); THIS IS NOT SQL;")]
    monkeypatch.setattr(db, "available_migrations", lambda: broken)
    with pytest.raises(sqlite3.OperationalError):
        db.migrate(conn)
    assert "ok_table" not in tables(conn)
    assert db.current_version(conn) == 0


def test_numbering_gap_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    class Entry:
        def __init__(self, name: str) -> None:
            self.name = name

        def read_text(self, encoding: str) -> str:
            return ""

    class Pkg:
        def iterdir(self) -> list[Entry]:
            return [Entry("0001_a.sql"), Entry("0003_c.sql"), Entry("readme.txt")]

    monkeypatch.setattr(db.resources, "files", lambda name: Pkg())
    with pytest.raises(RuntimeError):
        db.available_migrations()


def test_audit(tmp_path: Path) -> None:
    conn = db.open_db(tmp_path / "x.db")
    db.audit(conn, "user", "test", "t", "d")
    row = conn.execute("SELECT * FROM audit_log").fetchone()
    assert (row["actor"], row["action"]) == ("user", "test")


def test_backup_keeps_data(tmp_path: Path) -> None:
    from salesai.errors import SalesAIError

    path = tmp_path / "data" / "salesai.db"
    conn = db.open_db(path)
    _fill_v1(conn)
    dest = db.backup(path, tmp_path / "backups")
    copy = sqlite3.connect(dest)
    assert copy.execute("SELECT company FROM leads").fetchone()[0] == "株式会社A"
    with pytest.raises(SalesAIError):
        db.backup(tmp_path / "missing.db", tmp_path / "backups")
