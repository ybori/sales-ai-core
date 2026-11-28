"""送信アカウントとキーチェーン（イシュー #8）。T-15。"""

from __future__ import annotations

import sqlite3

import pytest

from salesai import accounts, credentials, rules
from salesai.errors import NotFoundError, ValidationError
from tests.conftest import MemoryKeyring

SECRET = "very-secret-app-password-123"


def test_add_update_disable(conn: sqlite3.Connection, memory_keyring: MemoryKeyring) -> None:
    acc = accounts.add_account(conn, address="Me@Gmail.com", password=SECRET, kind="gmail")
    assert acc.address == "me@gmail.com"
    assert (acc.host, acc.port, acc.security) == ("smtp.gmail.com", 465, "ssl")
    assert acc.imap_host == "imap.gmail.com"
    assert credentials.get_password("me@gmail.com") == SECRET
    acc = accounts.update_account(conn, acc.id, daily_cap=20, password="new-pass")
    assert acc.daily_cap == 20 and credentials.get_password(acc.address) == "new-pass"
    acc = accounts.set_enabled(conn, acc.id, False)
    assert not acc.enabled
    assert accounts.list_accounts(conn, enabled_only=True) == []
    assert len(accounts.list_accounts(conn)) == 1
    assert accounts.set_enabled(conn, acc.id, True).enabled


def test_validation(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError):
        accounts.add_account(conn, address="bad", password="x")
    with pytest.raises(ValidationError):
        accounts.add_account(conn, address="a@b.jp", password="")
    with pytest.raises(ValidationError):
        accounts.add_account(conn, address="a@b.jp", password="x", kind="smtp")  # host なし
    with pytest.raises(ValidationError):
        accounts.add_account(conn, address="a@b.jp", password="x", kind="other")
    with pytest.raises(ValidationError):
        accounts.add_account(
            conn,
            address="a@b.jp",
            password="x",
            kind="gmail",
            daily_cap=rules.HARD_MAX_PER_ACCOUNT + 1,
        )
    with pytest.raises(ValidationError):
        accounts.add_account(
            conn, address="a@b.jp", password="x", kind="smtp", host="h", port=25, security="tls13"
        )
    accounts.add_account(conn, address="a@b.jp", password="x", kind="smtp", host="h", port=587)
    with pytest.raises(ValidationError):
        accounts.add_account(conn, address="a@b.jp", password="x", kind="gmail")
    with pytest.raises(ValidationError):
        accounts.update_account(conn, 1, address="evil@x.jp")
    with pytest.raises(NotFoundError):
        accounts.get_account(conn, 999)
    assert accounts.get_account(conn, 1).security == "starttls"


def test_t15_password_not_in_db_or_audit(conn: sqlite3.Connection, home: object) -> None:
    accounts.add_account(conn, address="me@gmail.com", password=SECRET, kind="gmail")
    accounts.update_account(conn, 1, password=SECRET + "2")
    conn.execute("PRAGMA wal_checkpoint(FULL)")
    dump = "\n".join(conn.iterdump())
    assert SECRET not in dump
    from salesai.paths import Paths

    assert isinstance(home, Paths)
    for f in home.data.rglob("*"):
        if f.is_file():
            assert SECRET.encode() not in f.read_bytes(), f


def test_credentials_selftest_and_delete(memory_keyring: MemoryKeyring) -> None:
    ok, backend = credentials.selftest()
    assert ok and backend == "MemoryKeyring"
    credentials.set_password("x@y.jp", "p")
    credentials.delete_password("x@y.jp")
    credentials.delete_password("x@y.jp")  # 無くてもエラーにしない
    assert credentials.get_password("x@y.jp") is None


def test_selftest_reports_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    import keyring

    def broken(*a: object) -> None:
        raise RuntimeError("no backend")

    monkeypatch.setattr(keyring, "set_password", broken)
    ok, detail = credentials.selftest()
    assert not ok and "no backend" in detail


def test_gmail_app_password_spaces_are_removed(conn: sqlite3.Connection) -> None:
    """Gmail のアプリパスワードは「abcd efgh ijkl mnop」と表示される。空白を除いて保存する。"""
    acc = accounts.add_account(
        conn, address="me@gmail.example", password=" abcd efgh ijkl mnop ", kind="gmail"
    )
    assert credentials.get_password(acc.address) == "abcdefghijklmnop"
    accounts.update_account(conn, acc.id, password="wxyz wxyz wxyz wxyz")
    assert credentials.get_password(acc.address) == "wxyzwxyzwxyzwxyz"
    # Gmail 以外のパスワードは、空白も含めてそのまま使う
    other = accounts.add_account(
        conn, address="me@smtp.example", password="pass word", kind="smtp", host="h", port=587
    )
    assert credentials.get_password(other.address) == "pass word"
