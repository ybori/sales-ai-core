"""管理画面（イシュー #17〜#21、#24、#25）。T-07、T-14。"""

from __future__ import annotations

import re
import sqlite3
from typing import Any

import pytest
from fastapi.testclient import TestClient

from salesai import db, drafts, rules, settings, strategy
from salesai.paths import Paths
from salesai.web import server
from tests.conftest import FakeClock, add_lead, set_sender

TOKEN = "test-token"


@pytest.fixture
def client(home: Paths, conn: sqlite3.Connection) -> TestClient:
    # 送信時間帯の判定が実際の時刻に左右されないよう、時計を平日の午前に固定する
    app = server.create_app(home, token=TOKEN, clock=FakeClock())
    return TestClient(app, base_url="http://127.0.0.1:8765")


def assert_shown_error(r: Any) -> None:
    """下書きの操作が失敗したら、同じ画面をエラーつきで表示し直す（入力は捨てない）。"""
    assert r.status_code == 400, r.status_code
    assert 'class="flash ng"' in r.text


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


def test_screens_open_before_sending_is_set_up(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    """送信アドレスを登録する前でも、リスト集めや営業の設定の画面は開ける（送るときだけ要る）。"""
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/start"  # 最初は、はじめの準備へ
    for path in ("/home", "/queue", "/leads", "/report", "/history"):
        page = client.get(path, follow_redirects=False)
        assert page.status_code == 200, path
        # 次にやることの案内はホームにだけ出す（ほかの画面ではボタンにかぶるため）
        assert ("次にやること" in page.text) is (path == "/home"), path


def test_setup_screen_flow(client: TestClient, conn: sqlite3.Connection) -> None:
    page = client.get("/setup")
    assert page.status_code == 200 and "送信の準備" in page.text
    r = post(
        client,
        "/setup/sender",
        {
            "back": "/setup",
            "sender_name": "山田",
            "sender_company": "テスト株式会社",
            "sender_address": "東京都千代田区1-1-1",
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
            "sender_address": "東京都千代田区1-1-1",
            "sender_contact": "03-0000-0000",
            "test_mode_present": "1",
            "test_mode": "1",
        },
    )
    post(client, "/setup/account", {"kind": "gmail", "address": "me@gmail.com", "password": "p"})
    # 送信アドレスは慣らし期間（1日10通）だが、1通なら送れる
    d = make_draft(conn)
    page = client.get(f"/queue?id={d['id']}")
    assert "AIの本文です。" in page.text and "本文の下に付く署名" in page.text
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
    # 直してほしい点が空でも、1ボタンで作り直しを頼める
    d3 = make_draft(conn, 3)
    assert post(client, f"/drafts/{d3['id']}/redo", {"comment": ""}).status_code == 303
    assert drafts.get_draft(conn, d3["id"])["redo_comment"] == drafts.DEFAULT_REDO
    post(client, f"/drafts/{d1['id']}/redo", {"comment": "短く"})
    post(client, f"/drafts/{d2['id']}/reject")
    assert drafts.get_draft(conn, d1["id"])["status"] == "redo_requested"
    assert drafts.get_draft(conn, d2["id"])["status"] == "rejected"
    r = post(client, f"/drafts/{d1['id']}/approve")  # 再作成依頼中は承認できない
    assert_shown_error(r)
    assert post(client, f"/drafts/{d1['id']}/bogus").status_code == 404
    page = client.get("/queue?status=redo_requested")
    assert "短く" in page.text
    assert 'class="on" aria-current="page">作り直し中' in page.text  # 開いているタブが分かる
    assert 'aria-current="page">却下' in client.get("/queue?status=rejected").text
    # AI が書き直せなかった文面は、作り直し中のまま人が却下できる
    assert "書き直せなかったとき" in client.get(f"/queue?status=redo_requested&id={d1['id']}").text
    post(client, f"/drafts/{d1['id']}/reject")
    assert drafts.get_draft(conn, d1["id"])["status"] == "rejected"


def test_body_over_limit_cannot_be_saved(client: TestClient, conn: sqlite3.Connection) -> None:
    setup_done(conn)
    d = make_draft(conn)
    r = post(client, f"/drafts/{d['id']}/save", {"subject": "新しい件名", "body": "あ" * 501})
    assert_shown_error(r)
    # 入力した件名と本文は消えずに残る
    assert 'value="新しい件名"' in r.text and "あ" * 501 in r.text
    assert drafts.get_draft(conn, d["id"])["subject"] != "新しい件名"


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
    # 版の差分を、写しから表示する（Git なし）
    p = home.strategy / "messaging.md"
    p.write_text(p.read_text("utf-8").replace("件名: 40", "件名: 30"), "utf-8")
    strategy.commit(conn, home.profile, home.strategy, "件名を短く")
    page = client.get("/history")
    assert "件名: 30" in page.text and "前の版からの変更内容" in page.text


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
    assert_shown_error(r)  # 上限を超えたままでは保存も承認もできない
    conn.execute("UPDATE form_maps SET char_limit = ?", (2 + reserve,))
    r = post(client, f"/drafts/{d['id']}/approve")
    assert_shown_error(r)
    assert drafts.get_draft(conn, d["id"])["status"] == "draft"


# ---- 画面の使い勝手の修正（UI 点検で見つかったもの） ------------------------------------


def test_settings_are_saved_all_or_nothing(client: TestClient, conn: sqlite3.Connection) -> None:
    """1つでも不正な値があれば、他の欄も保存しない（途中まで保存されない）。"""
    setup_done(conn)
    before = settings.get(conn, "sender_name")
    r = post(
        client,
        "/setup/sender",
        {"back": "/settings", "sender_name": "変更後", "min_interval_seconds": "10"},
    )
    assert "error=" in r.headers["location"]
    assert settings.get(conn, "sender_name") == before


def test_settings_reject_empty_sender_and_no_weekdays(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    setup_done(conn)
    r = post(client, "/setup/sender", {"back": "/settings", "sender_name": "  "})
    assert "error=" in r.headers["location"]
    assert settings.get(conn, "sender_name").strip()
    r = post(client, "/setup/sender", {"back": "/settings", "window_days_present": "1"})
    assert "%E6%9B%9C%E6%97%A5" in r.headers["location"]  # 「曜日」を選ぶよう伝える
    assert settings.get(conn, "window_days")


def test_mode_only_form_says_which_mode(client: TestClient, conn: sqlite3.Connection) -> None:
    setup_done(conn)
    r = post(client, "/setup/sender", {"back": "/settings", "test_mode_present": "1"})
    assert settings.get(conn, "test_mode") == "0"
    page = client.get(r.headers["location"])
    assert "本番モードにしました" in page.text


def test_connection_test_with_empty_input_explains(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    r = post(client, "/setup/test", {"kind": "gmail"})
    assert r.status_code == 200
    assert "メールアドレスとパスワードを入力してください" in r.text
    r = post(client, "/setup/test", {"kind": "smtp", "address": "a@b.example", "password": "x"})
    assert "SMTP のホストとポート" in r.text
    r = post(
        client,
        "/setup/test",
        {"kind": "smtp", "address": "a@b.example", "password": "x", "host": "h", "port": "x"},
    )
    assert "ポート番号は数字で" in r.text


def test_connection_errors_are_explained() -> None:
    import smtplib
    import socket

    from salesai.connectivity import explain

    assert "STARTTLS" in explain(smtplib.SMTPNotSupportedError("STARTTLS extension not supported"))
    assert "アプリパスワード" in explain(smtplib.SMTPAuthenticationError(535, b"not accepted"))
    assert "ホスト名とポート番号" in explain(ConnectionRefusedError(61, "refused"))
    assert "ホスト名を確認" in explain(socket.gaierror(8, "nodename"))


def test_queue_badge_counts_only_drafts_waiting_for_approval(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    setup_done(conn)
    d1 = make_draft(conn, 1)
    make_draft(conn, 2)
    post(client, f"/drafts/{d1['id']}/approve")
    page = client.get("/queue")
    assert re.search(r'title="確かめていない文面">1<', page.text)
    assert ">承認待ち<" in page.text  # 状態は日本語で表示する（draft ではなく）
    assert "ロジック v" not in page.text  # 版の番号は利用者に見せない


def test_lead_eval_in_place_and_back_keeps_filters(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    setup_done(conn)
    add_lead(conn, 1)
    r = post(client, "/leads/1/eval", {"evaluation": "want"}, headers={"HX-Request": "true"})
    assert r.status_code == 204
    r = post(client, "/leads/1/exclude", {"back": "/leads?eligibility=ok&page=2"})
    assert r.headers["location"].startswith("/leads?eligibility=ok&page=2")
    # 外のサイトへは戻さない
    r = post(client, "/leads/1/eval", {"evaluation": "no", "back": "https://evil.example/"})
    assert r.headers["location"].startswith("/leads")


def test_report_end_date_is_inclusive(
    client: TestClient, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """画面の終了日はその日を含む（集計には翌日 0 時を渡す）。"""
    from salesai import report

    seen: dict[str, Any] = {}
    real = report.build

    def spy(*a: Any, **kw: Any) -> Any:
        seen.setdefault("until", kw.get("until"))
        return real(*a, **kw)

    monkeypatch.setattr(report, "build", spy)
    setup_done(conn)
    page = client.get("/report?since=2026-11-28&until=2026-11-28")
    assert page.status_code == 200 and 'value="2026-11-28"' in page.text
    assert seen["until"].isoformat().startswith("2026-11-29T00:00")


def test_send_status_fragment(client: TestClient, conn: sqlite3.Connection) -> None:
    setup_done(conn)
    r = client.get("/send/status")
    assert r.status_code == 200 and r.headers.get("HX-Refresh") == "true"


def test_localtime_filter() -> None:
    assert server._localtime("2026-11-28T03:30:00+00:00") == "2026-11-28 12:30"
    assert server._localtime("") == ""
    assert server._localtime("not a date") == "not a date"


def test_safe_back() -> None:
    assert server._safe_back("/leads?q=1", "/x") == "/leads?q=1"
    for bad in ("https://evil.example/", "//evil.example", "", None, "leads"):
        assert server._safe_back(bad, "/x") == "/x"


def test_detect_mail_settings_endpoint(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from salesai import mailsetup

    monkeypatch.setattr(mailsetup, "lookup_mx", lambda d: ["route1.mx.cloudflare.net"])
    # 既定の引数は定義時に決まるので、detect も差し替えた lookup_mx を使うようにする
    real = mailsetup.detect
    monkeypatch.setattr(mailsetup, "detect", lambda a: real(a, mx_lookup=mailsetup.lookup_mx))
    r = post(client, "/setup/detect", {"address": "me@gmail.com"})
    assert r.json()["provider"] == "gmail" and r.json()["host"] == "smtp.gmail.com"
    r = post(client, "/setup/detect", {"address": "a@example.jp"})
    assert r.json()["provider"] == "cloudflare_routing" and r.json()["supported"] is False
    unknown = post(client, "/setup/detect", {"address": "x"}).json()
    assert unknown["found"] is False and unknown["steps"] and unknown["troubles"]
    gmail = post(client, "/setup/detect", {"address": "me@gmail.com"}).json()
    assert gmail["personal"] and gmail["personal_note"]  # 営業の送信元にはすすめない
    assert gmail["steps"][1]["url"] == "https://myaccount.google.com/apppasswords"
    # 書き込みと同じくトークンが要る（他のサイトから DNS を引かせない）
    assert client.post("/setup/detect", data={"address": "me@gmail.com"}).status_code == 403


def test_routine_switch_on_settings_page(client: TestClient, conn: sqlite3.Connection) -> None:
    from salesai import routine

    setup_done(conn)
    page = client.get("/settings")
    # アプリの定期実行（オン・オフ・時刻・自動更新）だけを出す。AI ツールの定期タスクは出さない
    assert "毎晩の準備" in page.text and "毎晩の準備の時刻" in page.text
    assert "未登録" not in page.text
    r = post(client, "/settings/routine", {"action": "disable"})
    assert "/settings" in r.headers["location"] and routine.enabled(conn) is False
    assert "オンにする</button>" in client.get("/settings").text
    post(client, "/settings/routine", {"action": "enable"})
    assert routine.enabled(conn) is True
    r = post(client, "/schedule", {"schedule_night": "01:30", "schedule_morning": "10:00"})
    assert r.headers["location"].startswith("/settings")
    assert 'value="01:30"' in client.get("/settings").text


def test_auto_send_switch_and_sent_tab(client: TestClient, conn: sqlite3.Connection) -> None:
    from salesai import autosend
    from tests.conftest import add_approved_draft

    setup_done(conn)
    page = client.get("/settings")
    assert "自動送信" in page.text and "自動送信をオンにする" in page.text
    post(client, "/settings/auto_send", {"action": "enable"})
    assert autosend.enabled(conn) is True
    assert "自動送信オン" in client.get("/queue").text
    # 自動で承認・送信したものを送信済みタブで見られる
    d = add_approved_draft(conn, 1)
    conn.execute("UPDATE drafts SET status = 'sent', approved_by = 'auto' WHERE id = ?", (d["id"],))
    d2 = add_approved_draft(conn, 2)
    conn.execute("UPDATE drafts SET status = 'sent' WHERE id = ?", (d2["id"],))
    page = client.get("/queue?status=sent&auto=1")
    assert "自動で承認" in page.text and "株式会社テスト1" in page.text
    assert "株式会社テスト2" not in page.text
    assert "株式会社テスト2" in client.get("/queue?status=sent").text
    # 自動チェックで止まった理由を表示する
    from salesai import drafts as drafts_mod
    from salesai import strategy

    d3 = drafts_mod.put_draft(
        conn,
        {"lead_id": add_lead(conn, 3)["id"], "subject": "s", "body": "確認中"},
        strategy.Limits(40, 500),
    )
    conn.execute(
        "UPDATE drafts SET auto_check = '書きかけの印が残っています' WHERE id = ?", (d3["id"],)
    )
    assert "自動チェックで止まりました" in client.get(f"/queue?id={d3['id']}").text
    post(client, "/settings/auto_send", {"action": "disable"})
    assert autosend.enabled(conn) is False


def test_sender_info_placeholders_are_rejected(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    setup_done(conn)
    for key, value in (("sender_address", "千葉県"), ("sender_contact", "000")):
        r = post(client, "/setup/sender", {"back": "/settings", key: value})
        assert "error=" in r.headers["location"]
        assert settings.get(conn, key) != value


def test_self_test_button(
    client: TestClient, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    from salesai import accounts, sender
    from salesai.errors import SalesAIError

    setup_done(conn)
    acc = accounts.list_accounts(conn)[0]
    page = client.get("/settings").text
    assert f"/settings/account/{acc.id}/self_test" in page and "自分宛てにテスト送信" in page
    calls: list[int] = []

    def fake(conn: object, account_id: int, **kw: object) -> dict[str, object]:
        calls.append(account_id)
        return {"to": acc.address, "message_id": "<x@y>", "sent_today": 1}

    monkeypatch.setattr(sender, "send_self_test", fake)
    r = post(client, f"/settings/account/{acc.id}/self_test")
    assert "成功" in r.text and acc.address in r.text and calls == [acc.id]

    def blocked(conn: object, account_id: int, **kw: object) -> dict[str, object]:
        raise SalesAIError("self_test_blocked", "テストメールを送れません", hint="1日 3 通まで")

    monkeypatch.setattr(sender, "send_self_test", blocked)
    r = post(client, f"/settings/account/{acc.id}/self_test")
    assert "失敗" in r.text and "3 通まで" in r.text


def test_connection_test_shows_next_tries_for_the_service(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ログインを断られたら、そのメールサービスでの「次に試すこと」を出す。"""
    from salesai import connectivity

    monkeypatch.setattr(
        connectivity,
        "check_smtp",
        lambda acc, pw=None: (False, f"{connectivity.AUTH_FAILED}。パスワードを確認してください"),
    )
    monkeypatch.setattr(connectivity, "check_imap", lambda acc, pw=None: (False, "x"))
    form = {"kind": "gmail", "address": "me@gmail.com", "password": "pw"}
    r = post(client, "/setup/test", form)
    assert "次に試すこと" in r.text and "https://myaccount.google.com/apppasswords" in r.text
    # 送信はできて受信だけ失敗（Gmail には受信だけの対処がないので出さない）
    monkeypatch.setattr(connectivity, "check_smtp", lambda acc, pw=None: (True, "ok"))
    assert "次に試すこと" not in post(client, "/setup/test", form).text
    # どちらも成功なら出さない
    monkeypatch.setattr(connectivity, "check_imap", lambda acc, pw=None: (True, "ok"))
    assert "次に試すこと" not in post(client, "/setup/test", form).text


def test_templates_screen(client: TestClient, conn: sqlite3.Connection) -> None:
    setup_done(conn)
    page = client.get("/templates")
    assert page.status_code == 200 and "文面の型" in page.text and "基本" in page.text
    assert "新しい型" in client.get("/templates?new=1").text
    r = post(
        client,
        "/templates/save",
        {"name": "ジム向け", "target": "区分 C", "body": "{{company}} 様\n（1文）"},
    )
    assert r.status_code == 303 and "type2.md" in r.headers["location"]
    assert "msg=" in r.headers["location"]
    page = client.get("/templates?file=type2.md")
    assert "ジム向け" in page.text and "区分 C" in page.text and "この型を削除する" in page.text
    r = post(client, "/templates/save", {"file": "type2.md", "name": "", "body": "{{price}}"})
    assert r.status_code == 400 and "{{price}}" in r.text  # 入れた内容を消さずに出し直す
    r = post(client, "/templates/delete", {"file": "type2.md"})
    assert r.status_code == 303 and "msg=" in r.headers["location"]
    r = post(client, "/templates/delete", {"file": "default.md"})  # 最後の1つ
    assert "error=" in r.headers["location"]
    page = client.get("/templates").text
    assert "この型を削除する" not in page and "型が1つだけのときは削除できません" in page


def test_template_add_keeps_input_on_error_and_starts_from_a_copy(
    client: TestClient, conn: sqlite3.Connection, home: Paths
) -> None:
    setup_done(conn)
    # 新しい型は、開いていた型の本文の写しから始まる
    page = client.get("/templates?new=1&base=default.md").text
    assert "「基本」の本文を写しました" in page and "{{sender_company}}" in page
    assert "この型を追加する" in page and "この型を削除する" not in page
    blank = client.get("/templates?new=1&base=none.md").text
    assert "本文を写しました" not in blank
    # 「使う相手」は、営業の設定の区分から選べる
    assert 'list="tpl_targets"' in page and "スクール・養成講座の運営者" in page
    # 保存できないときは、入れた内容をそのまま出し直す（打ち直さなくてよい）
    form = {
        "name": "工務店向け",
        "target": "工務店",
        "body": "{{company}} 様 {{foo}}",
        "copied": "基本",
    }
    r = post(client, "/templates/save", form)
    assert r.status_code == 400
    assert "{{foo}}" in r.text and 'value="工務店向け"' in r.text and 'value="工務店"' in r.text
    assert "「基本」の本文を写しました" in r.text and "新しい型" in r.text
    assert len(strategy.list_templates(home.strategy)) == 1
    # 消された型を直そうとしたときは、一覧に戻す
    r = post(client, "/templates/save", {"file": "gone.md", "name": "x", "body": "y"})
    assert r.status_code == 303 and "error=" in r.headers["location"]


def test_deleted_template_can_be_restored(
    client: TestClient, conn: sqlite3.Connection, home: Paths
) -> None:
    from urllib.parse import unquote_plus

    setup_done(conn)
    post(
        client, "/templates/save", {"name": "ジム向け", "target": "ジム", "body": "{{company}} 様"}
    )
    before = strategy.current_version(conn)
    r = post(client, "/templates/delete", {"file": "type2.md"})
    where = r.headers["location"]
    assert f"deleted=type2.md&v={before}" in where and "削除しました" in unquote_plus(where)
    assert not (home.strategy / "templates" / "type2.md").exists()
    page = client.get(where).text
    assert "「ジム向け」を間違えて消したときは" in page and "削除を取り消す" in page
    # ほかの設定は今のままで、型だけが戻る（新しい版になる）
    r = post(client, "/templates/restore", {"file": "type2.md", "version": before})
    assert r.status_code == 303 and "type2.md" in r.headers["location"]
    assert "削除を取り消しました" in unquote_plus(r.headers["location"])
    t = next(t for t in strategy.list_templates(home.strategy) if t.file == "type2.md")
    assert (t.name, t.target) == ("ジム向け", "ジム")
    assert strategy.current_version(conn) == before + 2
    # 戻せないものは、理由を出す
    for bad in ({"file": "type2.md", "version": "x"}, {"file": "../a.md", "version": before}):
        assert "error=" in post(client, "/templates/restore", bad).headers["location"]
    assert "/templates/restore" not in client.get("/templates?deleted=../a.md&v=1").text


def test_template_target_advice(client: TestClient, conn: sqlite3.Connection) -> None:
    setup_done(conn)
    assert "使う相手」が空の型が" not in client.get("/templates").text
    post(client, "/templates/save", {"name": "予備", "target": "", "body": "{{company}} 様"})
    assert "「使う相手」が空の型が 2 つあります" in client.get("/templates").text
    post(
        client,
        "/templates/save",
        {"file": "type2.md", "name": "予備", "target": "ジム", "body": "b"},
    )
    assert "使う相手」が空の型が" not in client.get("/templates").text
    post(
        client,
        "/templates/save",
        {"file": "default.md", "name": "基本", "target": "スクール", "body": "{{company}} 様"},
    )
    assert "AI が近い型を選びます" in client.get("/templates").text


def test_template_with_numbers_not_in_settings_is_saved_with_a_warning(
    client: TestClient, conn: sqlite3.Connection, home: Paths
) -> None:
    from urllib.parse import unquote_plus

    setup_done(conn)
    path = home.strategy / "messaging.md"
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text.replace("## 使える実績\n", "## 使える実績\n- 12件の制作\n"), encoding="utf-8"
    )
    strategy.commit(conn, home.profile, home.strategy, "実績")
    form = {"file": "default.md", "name": "基本", "target": ""}
    r = post(client, "/templates/save", {**form, "body": "これまで12社の制作をお手伝いしました。"})
    where = unquote_plus(r.headers["location"])
    assert "保存しました" in where and "実績の数字に、見直すとよい点があります" in where
    assert "12社" in strategy.list_templates(home.strategy)[0].body  # 保存は止めない
    assert "実績の数字「12社」" in client.get("/templates?file=default.md").text
    r = post(client, "/templates/save", {**form, "body": "これまで12件の制作をお手伝いしました。"})
    assert "見直すとよい点" not in unquote_plus(r.headers["location"])
    assert "見直すとよい点" not in client.get("/templates?file=default.md").text


def test_signature_is_saved_and_previewed(client: TestClient, conn: sqlite3.Connection) -> None:
    setup_done(conn)
    r = post(
        client,
        "/setup/sender",
        {
            "back": "/settings",
            "sender_title": "営業部 部長",
            "sender_url": "https://x.example.jp/",
            "sender_signature": "営業時間 平日\r\n",
            "signature_line": "hyphen",
        },
    )
    assert "msg=" in r.headers["location"]
    assert settings.get(conn, "sender_title") == "営業部 部長"
    assert settings.get(conn, "signature_line") == "hyphen"
    page = client.get("/settings").text
    assert "相手に届くメールの末尾（見本）" in page and 'hx-post="/sender/preview"' in page
    assert 'value="hyphen" checked' in page
    # 見本は、保存の前から、入力中の値で送るときと同じ組み立てで出す
    sample = post(
        client,
        "/sender/preview",
        {"sender_title": "代表取締役", "sender_name": "鈴木", "signature_line": "equal"},
    ).text
    assert "代表取締役\u3000鈴木" in sample and "=" * 40 in sample
    assert "営業時間 平日" in sample  # 送らなかった欄は保存済みの値
    bad = post(client, "/sender/preview", {"sender_url": "x.jp", "sender_name": ""}).text
    assert "https:// から始まる" in bad and "（名前）" in bad
    for field, value in (
        ("sender_signature", "a\n" * 6),
        ("sender_url", "x.jp"),
        ("signature_line", "rainbow"),
        ("signature_line_custom", "https://evil.example/"),
    ):
        r = post(client, "/setup/sender", {"back": "/settings", field: value})
        assert "error=" in r.headers["location"], field


def test_sheet_export_and_feedback_buttons(client: TestClient, conn: sqlite3.Connection) -> None:
    import io

    from openpyxl import load_workbook

    from salesai import leads

    setup_done(conn)
    lead = add_lead(conn, 1)
    page = client.get("/leads").text
    # リストの画面は書き出すだけ（評価の取り込みは、AI の sheet-sync とコマンドで行う）
    assert "書き出す（.xlsx）" in page and "取り込む" not in page
    assert "/export/sheets.xlsx" in client.get("/report").text
    r = client.get("/export/sheets.xlsx")
    assert r.status_code == 200 and "spreadsheetml" in r.headers["content-type"]
    assert "attachment" in r.headers["content-disposition"]
    wb = load_workbook(io.BytesIO(r.content))
    assert "クライアント評価" in [c.value for c in wb["営業リスト"][1]]
    assert leads.get_lead(conn, int(lead["id"]))["client_eval"] in ("", None)
    assert client.post("/leads/feedback", headers={"X-CSRF-Token": TOKEN}).status_code in (404, 405)


def test_link_tracking_settings_and_queue_note(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    setup_done(conn)
    page = client.get("/settings").text
    assert "リンクの計測" in page and "utm_source=salesai" in page
    make_draft(conn, 1)
    assert "アクセス解析用の目印" not in client.get("/queue").text  # 説明は設定にだけ置く
    r = post(
        client,
        "/setup/sender",
        {
            "back": "/settings",
            "link_tracking_present": "1",
            "tracked_domains": "www.shop.example.jp",
        },
    )
    assert "msg=" in r.headers["location"]
    assert settings.get(conn, "link_tracking") == "0"
    assert settings.get(conn, "tracked_domains") == "shop.example.jp"
    assert "アクセス解析用の目印" not in client.get("/queue").text
    r = post(client, "/setup/sender", {"back": "/settings", "tracked_domains": "bad!"})
    assert "error=" in r.headers["location"]


def test_auto_update_switch_and_updated_banner(
    client: TestClient, conn: sqlite3.Connection, home: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup_done(conn)
    assert "自動更新" in client.get("/settings").text
    r = post(client, "/settings/auto_update", {"action": "disable"})
    assert "msg=" in r.headers["location"] and settings.get(conn, "auto_update") == "0"
    post(client, "/settings/auto_update", {"action": "enable"})
    assert settings.get(conn, "auto_update") == "1"
    assert "新しい版に更新されました" not in client.get("/settings").text
    # 起動した後にコードが更新されたら、開き直しを促す
    versions = iter(["0.1.0", "0.2.0"])
    monkeypatch.setattr(server._CodeVersion, "_read", lambda self: next(versions))
    app = server.create_app(home, token=TOKEN, clock=FakeClock())
    fresh = TestClient(app, base_url="http://127.0.0.1:8765")
    page = fresh.get("/settings").text
    assert "新しい版（v0.2.0）に更新されました" in page and "v0.1.0" in page


def _hint(page: str) -> str:
    m = re.search(r'<div class="ai-hint[^"]*" id="ai-hint".*?</div>', page, re.S)
    return m.group(0) if m else ""


def test_ai_hint_shows_the_next_step_until_setup_is_done(client: TestClient) -> None:
    """設定が終わるまでは、ホームで次にやることを出し続ける（閉じても、またホームを開くと出る）。

    ほかの画面では出さない（ボタンにかぶるため。進み具合は左の「はじめの準備」に出ている）。
    """
    hint = _hint(client.get("/home").text)
    assert "次にやること" in hint and 'data-persist="1"' in hint and "hidden" not in hint
    assert 'href="/start"' in hint
    for path in ("/leads", "/settings"):
        assert _hint(client.get(path).text) == "", path
    # はじめの準備の画面そのものでは出さない
    assert _hint(client.get("/start").text) == ""


def test_ai_hint_after_setup_depends_on_the_screen(
    client: TestClient, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """設定が終わったら、困りそうな画面でだけ出す。AI ができないことは勧めない。"""
    from salesai import onboarding

    monkeypatch.setattr(
        onboarding, "steps", lambda c, d: [{"done": True, "skipped": False, "now": False}]
    )
    monkeypatch.setattr(settings, "setup_complete", lambda c: True)
    # AI ツールとつなぐ前は、つなぐ案内だけ
    hint = _hint(client.get("/leads").text)
    assert 'href="/ai"' in hint and "data-persist" not in hint

    settings.set_value(conn, "ai_tool", "claude")
    assert "どんな相手を集めるか" in _hint(client.get("/leads").text)
    assert "何を書けばよいか" in _hint(client.get("/settings").text)
    assert _hint(client.get("/queue").text) == ""  # 承認待ちがなければ出さない
    add_lead(conn, 1)
    assert _hint(client.get("/leads").text) == ""
    set_sender(conn)
    assert _hint(client.get("/settings").text) == ""
    for page in (client.get(p).text for p in ("/leads", "/settings", "/home")):
        assert not re.search("パスワード|承認して|自動送信|同意", _hint(page))


def test_stylesheet_is_well_formed() -> None:
    """app.css の括弧がそろい、規則の外に宣言がはみ出していない（後ろの規則が効かなくなる）。"""
    import re as _re
    from pathlib import Path as _Path

    css = (_Path(server.__file__).parent / "static" / "app.css").read_text(encoding="utf-8")
    text = _re.sub(r"/\*.*?\*/", "", css, flags=_re.S)
    depth = 0
    for n, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if depth == 0 and stripped and not ("{" in stripped or stripped.startswith(("@", "}"))):
            raise AssertionError(f"app.css {n} 行目が、規則の外にあります: {stripped}")
        depth += stripped.count("{") - stripped.count("}")
        assert depth >= 0, f"app.css {n} 行目で、閉じる括弧が多すぎます"
    assert depth == 0
