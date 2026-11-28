"""管理画面（イシュー #17〜#21、#24、#25）。T-07、T-14。"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

import pytest
from fastapi.testclient import TestClient

from salesai import db, drafts, rules, settings
from salesai.paths import Paths
from salesai.web import server
from tests.conftest import FakeClock, add_lead, set_sender

TOKEN = "test-token"


@pytest.fixture
def client(home: Paths, conn: sqlite3.Connection) -> TestClient:
    # 送信時間帯の判定が実際の時刻に左右されないよう、時計を平日の午前に固定する
    app = server.create_app(home, token=TOKEN, clock=FakeClock())
    return TestClient(app, base_url="http://127.0.0.1:8765")


def post(client: TestClient, url: str, data: dict[str, Any] | None = None, **kw: Any) -> Any:
    return client.post(
        url, data={"csrf_token": TOKEN, **(data or {})}, follow_redirects=False, **kw
    )


def setup_done(conn: sqlite3.Connection) -> None:
    from datetime import UTC, datetime

    from salesai import accounts

    set_sender(conn)
    accounts.add_account(
        conn,
        address="me@sender.example",
        password="p",
        kind="smtp",
        host="127.0.0.1",
        port=1,
        security="plain",
        now=datetime(2026, 1, 1, tzinfo=UTC),
    )


def test_t14_binds_only_to_localhost(
    monkeypatch: pytest.MonkeyPatch, home: Paths, conn: sqlite3.Connection
) -> None:
    assert server.BIND_HOST == "127.0.0.1"
    called: dict[str, Any] = {}

    def fake_run(app: Any, **kw: Any) -> None:
        called.update(kw)

    import uvicorn

    monkeypatch.setattr(uvicorn, "run", fake_run)
    server.serve(home, port=9999, open_browser=False)
    assert called["host"] == "127.0.0.1" and called["port"] == 9999


def test_rejects_foreign_host_and_missing_token(client: TestClient) -> None:
    r = client.get("/setup", headers={"host": "evil.example"})
    assert r.status_code == 400
    r = client.post("/setup/sender", data={"sender_name": "x"}, follow_redirects=False)
    assert r.status_code == 403
    r = client.post("/setup/sender", data={"sender_name": "x", "csrf_token": "wrong"})
    assert r.status_code == 403


def test_redirects_to_setup_until_complete(client: TestClient, conn: sqlite3.Connection) -> None:
    for path in ("/", "/queue", "/leads", "/report", "/history"):
        r = client.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/setup", path
    setup_done(conn)
    assert client.get("/queue").status_code == 200


def test_setup_screen_flow(client: TestClient, conn: sqlite3.Connection) -> None:
    page = client.get("/setup")
    assert page.status_code == 200 and "初回セットアップ" in page.text
    r = post(
        client,
        "/setup/sender",
        {
            "back": "/setup",
            "sender_name": "山田",
            "sender_company": "テスト株式会社",
            "sender_address": "東京都",
            "sender_contact": "03-0000-0000",
            "daily_cap_total": "80",
            "min_interval_seconds": "120",
            "window_start": "09:00",
            "window_end": "18:00",
            "timezone": "Asia/Tokyo",
            "window_days_present": "1",
            "window_days": ["0", "1", "2"],
            "test_mode_present": "1",
            "test_mode": "1",
        },
    )
    assert r.status_code == 303 and "msg=" in r.headers["location"]
    assert settings.get(conn, "window_days") == "0,1,2"
    assert settings.get(conn, "test_mode") == "1"
    r = post(
        client,
        "/setup/account",
        {
            "back": "/setup",
            "kind": "gmail",
            "address": "me@gmail.com",
            "password": "app-pass",
            "daily_cap": "30",
        },
    )
    assert r.status_code == 303 and "error" not in r.headers["location"]
    assert settings.setup_complete(conn)
    # パスワードは DB に入らない
    assert "app-pass" not in "\n".join(conn.iterdump())


def test_connection_test_endpoint(client: TestClient, conn: sqlite3.Connection) -> None:
    from tests.support.mailservers import DummySmtp

    with DummySmtp(username="me@sender.example", password="pw") as smtp:
        r = post(
            client,
            "/setup/test",
            {
                "kind": "smtp",
                "address": "me@sender.example",
                "password": "pw",
                "host": "127.0.0.1",
                "port": str(smtp.port),
                "security": "plain",
            },
        )
        assert r.status_code == 200 and "成功" in r.text
    r = post(
        client,
        "/setup/test",
        {
            "kind": "smtp",
            "address": "x@y.jp",
            "password": "pw",
            "host": "127.0.0.1",
            "port": "1",
            "security": "plain",
        },
    )
    assert "失敗" in r.text


def test_settings_reject_values_above_hard_max(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    setup_done(conn)
    r = post(
        client,
        "/setup/sender",
        {"back": "/settings", "daily_cap_total": str(rules.HARD_MAX_TOTAL + 1)},
    )
    assert "error=" in r.headers["location"]
    assert settings.get(conn, "daily_cap_total") == "100"
    r = post(client, "/settings/account/1", {"daily_cap": str(rules.HARD_MAX_PER_ACCOUNT + 1)})
    assert "error=" in r.headers["location"]
    r = post(client, "/setup/sender", {"back": "/settings", "daily_cap_total": "30"})
    assert "msg=" in r.headers["location"]
    actions = [row["action"] for row in conn.execute("SELECT action FROM audit_log")]
    assert "setting.change" in actions


def test_settings_suppression_and_accounts(client: TestClient, conn: sqlite3.Connection) -> None:
    setup_done(conn)
    assert client.get("/settings").status_code == 200
    post(
        client,
        "/settings/suppression",
        {"kind": "domain", "value": "https://www.rival.example.jp/"},
    )
    post(client, "/settings/suppression", {"kind": "email", "value": "bad"})
    rows = conn.execute("SELECT value, kind, reason FROM suppressions").fetchall()
    assert [tuple(r) for r in rows] == [("rival.example.jp", "domain", "除外ドメイン")]
    post(client, "/settings/suppression", {"action": "delete", "id": "1"})
    assert conn.execute("SELECT COUNT(*) FROM suppressions").fetchone()[0] == 0
    post(client, "/settings/account/1", {"action": "disable"})
    assert conn.execute("SELECT enabled FROM accounts").fetchone()[0] == 0
    r = post(client, "/settings/export")
    assert "msg=" in r.headers["location"]


def make_draft(conn: sqlite3.Connection, n: int = 1) -> dict[str, Any]:
    from salesai import strategy

    lead = add_lead(conn, n)
    return drafts.put_draft(
        conn,
        {"lead_id": lead["id"], "subject": "AIの件名", "body": "AIの本文です。"},
        strategy.Limits(40, 500),
    )


def test_m3_register_edit_approve_and_dry_run_send(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    """M3 の完了条件：画面だけで「アドレス登録→編集→承認」ができ、試験モードで送信まで通る。"""
    post(
        client,
        "/setup/sender",
        {
            "back": "/setup",
            "sender_name": "山田",
            "sender_company": "テスト株式会社",
            "sender_address": "東京都",
            "sender_contact": "03",
            "test_mode_present": "1",
            "test_mode": "1",
        },
    )
    post(client, "/setup/account", {"kind": "gmail", "address": "me@gmail.com", "password": "p"})
    # 送信アドレスは慣らし期間（1日10通）だが、1通なら送れる
    d = make_draft(conn)
    page = client.get(f"/queue?id={d['id']}")
    assert "AIの本文です。" in page.text and "固定フッター" in page.text
    post(client, f"/drafts/{d['id']}/save", {"subject": "人の件名", "body": "人の本文です。"})
    page = client.get(f"/queue?id={d['id']}")
    assert "<ins>" in page.text  # AI案との差分
    post(client, f"/drafts/{d['id']}/approve", {"subject": "人の件名", "body": "人の本文です。"})
    assert drafts.get_draft(conn, d["id"])["status"] == "approved"
    r = client.post("/send/preview", headers={"X-CSRF-Token": TOKEN})
    assert "送信予定" in r.text
    r = post(client, "/send/start")
    assert r.status_code == 303
    job = client.app.state.send_job  # type: ignore[attr-defined]
    assert job.last is not None, job.error
    assert job.last["summary"]["results"] == {"sent": 1} and job.last["dry_run"]
    assert drafts.get_draft(conn, d["id"])["status"] == "sent"
    final = conn.execute("SELECT body_final, body_ai FROM drafts").fetchone()
    assert (final["body_final"], final["body_ai"]) == ("人の本文です。", "AIの本文です。")


def test_t07_edit_after_approval_requires_reapproval(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    setup_done(conn)
    d = make_draft(conn)
    drafts.approve(conn, d["id"])
    post(client, f"/drafts/{d['id']}/save", {"subject": "変更", "body": "変更後"})
    assert drafts.get_draft(conn, d["id"])["status"] == "draft"


def test_reject_and_redo(client: TestClient, conn: sqlite3.Connection) -> None:
    setup_done(conn)
    d1 = make_draft(conn, 1)
    d2 = make_draft(conn, 2)
    r = post(client, f"/drafts/{d1['id']}/redo", {"comment": ""})
    assert "error=" in r.headers["location"]
    post(client, f"/drafts/{d1['id']}/redo", {"comment": "短く"})
    post(client, f"/drafts/{d2['id']}/reject")
    assert drafts.get_draft(conn, d1["id"])["status"] == "redo_requested"
    assert drafts.get_draft(conn, d2["id"])["status"] == "rejected"
    r = post(client, f"/drafts/{d1['id']}/approve")  # 再作成依頼中は承認できない
    assert "error=" in r.headers["location"]
    assert post(client, f"/drafts/{d1['id']}/bogus").status_code == 404
    page = client.get("/queue?status=redo_requested")
    assert "短く" in page.text


def test_body_over_limit_cannot_be_saved(client: TestClient, conn: sqlite3.Connection) -> None:
    setup_done(conn)
    d = make_draft(conn)
    r = post(client, f"/drafts/{d['id']}/save", {"subject": "s", "body": "あ" * 501})
    assert "error=" in r.headers["location"]


def test_leads_page_and_exclude(client: TestClient, conn: sqlite3.Connection) -> None:
    setup_done(conn)
    add_lead(conn, 1)
    add_lead(conn, 2, no_solicit_text="営業お断り")
    page = client.get("/leads")
    assert "株式会社テスト1" in page.text and "営業お断り" in page.text
    post(client, "/leads/1/exclude", {"reason": "取引先"})
    assert conn.execute("SELECT eligibility FROM leads WHERE id=1").fetchone()[0] == "excluded"
    assert "株式会社テスト2" in client.get("/leads?eligibility=no_solicit").text
    assert "株式会社テスト1" not in client.get("/leads?eligibility=ok").text


def test_report_and_history_pages(
    client: TestClient, conn: sqlite3.Connection, home: Paths
) -> None:
    setup_done(conn)
    d = make_draft(conn)
    drafts.approve(conn, d["id"])
    from tests.conftest import FakeClock

    clock = FakeClock()
    from salesai import sender

    sender.run(conn, dry_run=True, clock=clock, sleep=clock.sleep)
    page = client.get("/report?dry=1")
    assert page.status_code == 200 and "送信 1 通" in page.text
    assert client.get("/report?since=2026-01-01&until=bad").status_code == 200
    # 要確認の表示と解決
    conn.execute("UPDATE sends SET result = 'pending'")
    page = client.get("/report")
    assert "要確認" in page.text
    post(client, "/sends/1/resolve", {"delivered": "1"})
    assert conn.execute("SELECT result FROM sends").fetchone()[0] == "sent"
    page = client.get("/history")
    assert "v1" in page.text and "使用中" in page.text


def test_pages_render_quickly_with_many_rows(client: TestClient, conn: sqlite3.Connection) -> None:
    """NFR-09: リード1,000件、送信記録10,000件で、各画面が1秒以内に表示される。"""
    import time

    setup_done(conn)
    conn.execute("BEGIN")
    for i in range(1000):
        conn.execute(
            "INSERT INTO leads(company, domain, url, source_url, eligibility, created_at,"
            " updated_at, email) VALUES (?, ?, ?, ?, 'ok', 't', 't', ?)",
            (
                f"会社{i}",
                f"c{i}.example.jp",
                f"https://c{i}.example.jp",
                "https://s.example",
                f"info@c{i}.example.jp",
            ),
        )
    for i in range(10000):
        conn.execute(
            "INSERT INTO drafts(lead_id, channel, subject_ai, subject, body_ai, body_final, status,"
            " strategy_version, created_at, updated_at) VALUES (?, 'email', 's', 's', 'b', 'b',"
            " 'sent', 1, 't', 't')",
            (i % 1000 + 1,),
        )
        conn.execute(
            "INSERT INTO sends(draft_id, account_id, channel, result, strategy_version, sent_at,"
            " message_id) VALUES (?, 1, 'email', 'sent', 1, '2026-11-30T01:00:00+00:00', ?)",
            (i + 1, f"<m{i}@x>"),
        )
    conn.execute("COMMIT")
    for path in ("/queue", "/leads", "/report", "/history", "/settings"):
        start = time.perf_counter()
        assert client.get(path).status_code == 200
        assert time.perf_counter() - start < 1.0, path


def test_static_htmx_is_bundled(client: TestClient) -> None:
    r = client.get("/static/htmx.min.js")
    assert r.status_code == 200 and "htmx" in r.text
    page = client.get("/setup")
    assert not re.search(r"<script[^>]+src=\"https?://", page.text)  # 外部から読み込まない
    _ = db


def test_client_eval_and_deal_from_screens(client: TestClient, conn: sqlite3.Connection) -> None:
    setup_done(conn)
    add_lead(conn, 1, category="A", fit_score=80, fit_reason="業種: 30")
    page = client.get("/leads?category=school&sort=score")
    assert "スクール・養成講座の運営者" in page.text and "業種: 30" in page.text
    post(client, "/leads/1/eval", {"evaluation": "want", "note": "優先"})
    assert conn.execute("SELECT client_eval FROM leads").fetchone()[0] == "want"
    r = post(client, "/leads/1/eval", {"evaluation": "bogus"})
    assert "error=" in r.headers["location"]
    assert "error=" in client.get("/leads?category=zzz", follow_redirects=False).headers["location"]
    post(client, "/leads/1/deal", {"status": "meeting_set", "next_action": "12/5"})
    page = client.get("/report")
    assert "営業分析" in page.text and "返信・商談" in page.text and "12/5" in page.text
    r = post(client, "/leads/1/deal", {"status": "bogus"})
    assert "error=" in r.headers["location"]


def test_form_draft_in_queue(client: TestClient, conn: sqlite3.Connection) -> None:
    from salesai import formmap, leads, strategy

    setup_done(conn)
    lead = leads.add_lead(
        conn,
        leads.parse_input(
            {
                "company": "F",
                "url": "https://f.example.jp",
                "source_url": "https://f.example.jp",
                "form_url": "https://f.example.jp/contact",
                "business": "ジム",
            }
        ),
    )
    reserve = drafts.form_footer_length(conn)
    formmap.put(
        conn,
        {
            "lead_id": lead["id"],
            "form_url": "https://f.example.jp/contact",
            "fields": [{"selector": "#m", "value": "body"}],
            "submit": "#s",
            "char_limit": 30 + reserve,
        },
    )
    d = drafts.put_draft(
        conn,
        {"lead_id": lead["id"], "channel": "form", "subject": "s", "body": "短い本文"},
        strategy.Limits(40, 500),
    )
    page = client.get(f"/queue?id={d['id']}")
    assert "フォーム" in page.text and 'data-max="30"' in page.text and "署名" in page.text
    r = post(client, f"/drafts/{d['id']}/save", {"subject": "s", "body": "あ" * 31})
    assert "error=" in r.headers["location"]  # 上限を超えたままでは保存も承認もできない
    conn.execute("UPDATE form_maps SET char_limit = ?", (2 + reserve,))
    r = post(client, f"/drafts/{d['id']}/approve")
    assert "error=" in r.headers["location"]
    assert drafts.get_draft(conn, d["id"])["status"] == "draft"
