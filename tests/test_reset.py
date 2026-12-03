"""最初からやり直す（リセット）：範囲ごとに消し、停止リストと送信の記録は残し、控えから戻せる。"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from salesai import accounts, cli, credentials, reset, settings, strategy, terms
from salesai.errors import NotFoundError, ValidationError
from salesai.paths import Paths
from salesai.web import server
from tests.conftest import add_approved_draft, add_lead, set_sender

NOW = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)


def _account(conn: sqlite3.Connection, n: int) -> accounts.Account:
    return accounts.add_account(
        conn,
        address=f"me{n}@sender.example",
        password=f"pass{n}",
        host="smtp.sender.example",
        port=587,
        security="starttls",
        now=NOW,
    )


def _sent(conn: sqlite3.Connection, draft: dict[str, Any], account_id: int) -> None:
    """送った記録（と、その返信）を作る。"""
    cur = conn.execute(
        "INSERT INTO sends(draft_id, account_id, channel, result, strategy_version, sent_at)"
        " VALUES (?, ?, 'email', 'sent', 1, '2026-12-01T00:00:00+00:00')",
        (draft["id"], account_id),
    )
    conn.execute("UPDATE drafts SET status = 'sent' WHERE id = ?", (draft["id"],))
    conn.execute(
        "INSERT INTO replies(send_id, account_id, kind, received_at)"
        " VALUES (?, ?, 'unsubscribe', '2026-12-02T00:00:00+00:00')",
        (cur.lastrowid, account_id),
    )
    conn.execute(
        "INSERT INTO suppressions(value, kind, reason, created_at)"
        " VALUES ('company1.example.jp', 'domain', '配信停止', '2026-12-02T00:00:00+00:00')"
    )


@pytest.fixture
def filled(home: Paths, conn: sqlite3.Connection) -> dict[str, Any]:
    """送った相手1社・送っていない相手2社・送信アドレス2つ・送信者情報がある状態。"""
    set_sender(conn)
    used, spare = _account(conn, 1), _account(conn, 2)
    sent = add_approved_draft(conn, 1)
    _sent(conn, sent, used.id)
    add_approved_draft(conn, 2)
    add_lead(conn, 3)
    conn.execute(
        "INSERT INTO lead_candidates(domain, company, url, source_kind, source_list, status,"
        " created_at) VALUES ('c.example.jp', 'C', 'https://c.example.jp/', 'list', '', 'new',"
        " '2026-12-01')"
    )
    conn.execute(
        "INSERT INTO lead_prechecks(domain, checked_at) VALUES ('c.example.jp', '2026-12-01')"
    )
    path = home.strategy / "messaging.md"
    path.write_text(path.read_text(encoding="utf-8") + "\n書き換えた\n", encoding="utf-8")
    strategy.commit(conn, home.profile, home.strategy, "自社用に変えた", actor="user")
    return {"used": used, "spare": spare, "sent": sent}


def _count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])  # noqa: S608


def test_preview_counts_what_goes_and_what_stays(
    home: Paths, conn: sqlite3.Connection, filled: dict[str, Any]
) -> None:
    p = reset.preview(conn, home)
    assert p["strategy"]["files"] >= 1
    assert p["sending"] == {"accounts": 2, "kept_accounts": 1, "sender": True}
    assert p["leads"] == {"leads": 2, "drafts": 1, "kept_leads": 1}
    assert p["kept"] == {"suppressions": 1, "sends": 1, "replies": 1}


def test_needs_the_word_and_a_scope(home: Paths, conn: sqlite3.Connection) -> None:
    with pytest.raises(ValidationError) as e:
        reset.run(conn, home, ("leads",), "りせっと")
    assert e.value.code == "confirm_required"
    with pytest.raises(ValidationError):
        reset.parse_scopes([])
    assert reset.parse_scopes(["leads", "strategy"]) == ("strategy", "leads")
    assert reset.parse_scopes(["all"]) == ("all", "strategy", "sending", "leads")
    assert reset.list_backups(home) == []  # 断ったときは控えも取らない


def test_strategy_goes_back_to_the_example_as_a_new_version(
    home: Paths, conn: sqlite3.Connection, filled: dict[str, Any]
) -> None:
    before = strategy.current_version(conn)
    out = reset.run(conn, home, ("strategy",), "リセット", NOW)
    assert out["strategy_version"] == before + 1
    example = (home.profile_example / "strategy" / "messaging.md").read_text(encoding="utf-8")
    assert (home.strategy / "messaging.md").read_text(encoding="utf-8") == example
    assert strategy.strategy_changes(conn, home.profile, home.strategy) == []
    # 控えに、前の設定が残っている
    saved = reset.list_backups(home)[0].path / "strategy" / "messaging.md"
    assert "書き換えた" in saved.read_text(encoding="utf-8")
    # 見本と同じなら、版を増やさない
    assert (
        reset.run(conn, home, ("strategy",), "リセット", NOW + timedelta(seconds=1))[
            "strategy_version"
        ]
        is None
    )


def test_sending_keeps_used_addresses_stopped_and_removes_passwords(
    home: Paths, conn: sqlite3.Connection, filled: dict[str, Any]
) -> None:
    settings.set_value(conn, "auto_send", "1")
    settings.set_value(conn, "ai_tool", "codex")
    out = reset.run(conn, home, ("sending",), "リセット", NOW)
    assert out["accounts_removed"] == 1 and out["accounts_kept"] == 1
    left = accounts.list_accounts(conn)
    assert [a.address for a in left] == ["me1@sender.example"] and not left[0].enabled
    assert credentials.get_password("me1@sender.example") is None
    assert credentials.get_password("me2@sender.example") is None
    assert settings.get(conn, "sender_company") == "" and settings.get(conn, "auto_send") == "0"
    assert settings.get(conn, "ai_tool") == "codex"  # 全部でなければ、AI の接続は残す
    assert _count(conn, "suppressions") == 1 and _count(conn, "sends") == 1


def test_leads_keep_only_sent_ones(
    home: Paths, conn: sqlite3.Connection, filled: dict[str, Any]
) -> None:
    out = reset.run(conn, home, ("leads",), "リセット", NOW)
    assert out == {**out, "leads_removed": 2, "drafts_removed": 1}
    assert [r[0] for r in conn.execute("SELECT id FROM drafts")] == [filled["sent"]["id"]]
    assert _count(conn, "leads") == 1
    for table in ("lead_candidates", "lead_prechecks"):
        assert _count(conn, table) == 0
    assert _count(conn, "suppressions") == 1 and _count(conn, "replies") == 1


@pytest.mark.real_terms
def test_all_also_resets_ai_terms_and_the_first_steps(
    home: Paths, conn: sqlite3.Connection, filled: dict[str, Any]
) -> None:
    settings.set_value(conn, "ai_tool", "codex")
    settings.set_value(conn, "onboard_mail", "1")
    terms.agree(conn)
    reset.run(conn, home, reset.parse_scopes(["all"]), "リセット", NOW)
    assert settings.get(conn, "ai_tool") == "" and settings.get(conn, "onboard_mail") == ""
    assert not terms.agreed(conn)
    # 同意した記録そのものは残る
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'terms.agree'").fetchone()[0]
    assert _count(conn, "suppressions") == 1


def test_restore_brings_back_the_state_before_the_reset(
    home: Paths, conn: sqlite3.Connection, filled: dict[str, Any]
) -> None:
    reset.run(conn, home, ("strategy", "leads"), "リセット", NOW)
    assert _count(conn, "leads") == 1
    name = reset.list_backups(home)[0].name
    reset.restore(conn, home, name)
    assert _count(conn, "leads") == 3
    assert "書き換えた" in (home.strategy / "messaging.md").read_text(encoding="utf-8")
    assert strategy.strategy_changes(conn, home.profile, home.strategy) == []
    assert len(reset.list_backups(home)) == 2  # 戻す前の状態も控えに取った
    with pytest.raises(NotFoundError):
        reset.restore(conn, home, "../salesai")


def test_only_the_newest_backups_are_kept(home: Paths, conn: sqlite3.Connection) -> None:
    for i in range(reset.BACKUP_KEEP + 2):
        reset.make_backup(conn, home, NOW + timedelta(seconds=i))
    kept = reset.list_backups(home)
    assert len(kept) == reset.BACKUP_KEEP and kept[0].name.endswith("100011")
    assert all(b.path.is_relative_to(home.data) for b in kept)  # 作業フォルダの中だけ


def test_ai_has_no_command_to_reset(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["reset", "--json"])
    capsys.readouterr()


def test_reset_screen(home: Paths, conn: sqlite3.Connection, filled: dict[str, Any]) -> None:
    client = TestClient(server.create_app(home, token="t"), base_url="http://127.0.0.1")
    assert 'href="/settings/reset"' in client.get("/settings").text
    page = client.get("/settings/reset").text
    assert "送っていないリード 2 件と下書き 1 件" in page
    assert "停止リスト（送らない相手 1 件）" in page and "まだ控えはありません" in page
    r = client.post(
        "/settings/reset",
        data={"csrf_token": "t", "scope": "leads", "confirm": "はい"},
        follow_redirects=False,
    )
    assert "error=" in r.headers["location"] and _count(conn, "leads") == 3
    r = client.post(
        "/settings/reset",
        data={"csrf_token": "t", "scope": "leads", "confirm": "リセット"},
        follow_redirects=False,
    )
    assert "msg=" in r.headers["location"] and _count(conn, "leads") == 1
    page = client.get("/settings/reset").text
    assert "この控えに戻す" in page
    name = reset.list_backups(home)[0].name
    client.post("/settings/reset/restore", data={"csrf_token": "t", "name": name})
    assert _count(conn, "leads") == 3
    r = client.post(
        "/settings/reset",
        data={"csrf_token": "t", "scope": "all", "confirm": "リセット"},
        follow_redirects=False,
    )
    assert r.headers["location"].startswith("/start")
