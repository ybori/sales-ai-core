"""はじめの準備：上から順に、迷わず使い始められる（手順の進み具合・あとで・済んだらホーム）。"""

from __future__ import annotations

import sqlite3
from typing import Any

import pytest
from fastapi.testclient import TestClient

from salesai import onboarding, settings
from salesai.paths import Paths
from salesai.web import server
from tests.conftest import FakeClock, add_lead
from tests.test_web import TOKEN, make_draft, setup_done


@pytest.fixture
def client(home: Paths, conn: sqlite3.Connection) -> TestClient:
    app = server.create_app(home, token=TOKEN, clock=FakeClock())
    return TestClient(app, base_url="http://127.0.0.1:8765")


def post(client: TestClient, url: str, data: dict[str, Any] | None = None) -> Any:
    return client.post(url, data={"csrf_token": TOKEN, **(data or {})}, follow_redirects=False)


def now_key(conn: sqlite3.Connection, home: Paths) -> str:
    return next(s["key"] for s in onboarding.steps(conn, home.strategy) if s["now"])


def test_strategy_step_needs_a_saved_business(home: Paths, conn: sqlite3.Connection) -> None:
    """見本のままの営業の設定では、営業の設定の手順は済んでいない。"""
    assert not onboarding._strategy_done(conn, home.strategy)


def test_steps_in_order_with_later(
    client: TestClient, home: Paths, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 利用条件はテストでは同意済み。最初は AI ツール
    assert now_key(conn, home) == "ai"
    page = client.get("/start").text
    assert "1 / 7 済み" in page and "AI ツールを選ぶ" in page and "いまここ" in page
    assert client.get("/", follow_redirects=False).headers["location"] == "/start"

    # AI ツールを選ぶと、はじめの準備に戻る
    r = post(client, "/ai/select", {"tool": "codex"})
    assert r.headers["location"].startswith("/start")

    monkeypatch.setattr(onboarding, "_strategy_done", lambda conn, d: True)
    assert now_key(conn, home) == "mail"
    page = client.get("/start").text
    # 見本のままの文面では決めさせず、AI に最初の案を頼む
    assert "AI に最初の案を作ってもらう" in page and "これで決める" not in page
    tpl = next((home.strategy / "templates").glob("*.md"))
    tpl.write_text(
        tpl.read_text("utf-8") + "\n事例を1枚お送りしてもよろしいでしょうか。\n", "utf-8"
    )
    page = client.get("/start").text
    assert "送られるメールの見本" in page and "これで決める" in page and "AI と話して直す" in page

    # 文面を決める → リストを集める（あとでにできる）
    post(client, "/start/mail")
    assert settings.get(conn, onboarding.MAIL_KEY) == "1"
    assert now_key(conn, home) == "collect"
    assert "リストを集める" in client.get("/start").text
    post(client, "/start/skip", {"key": "collect"})
    assert now_key(conn, home) == "sending"
    # あとでにできない手順は飛ばせない
    post(client, "/start/skip", {"key": "mail"})
    assert "mail" not in settings.get(conn, onboarding.SKIP_KEY)

    post(client, "/start/skip", {"key": "sending"})
    assert now_key(conn, home) == "nightly"
    # あとでにした手順は、ページの中に残って、あとから進められる
    assert "登録する" in client.get("/start").text

    # 毎晩の準備を決めると、すべて済んでホームへ
    r = post(client, "/start/nightly", {"action": "off"})
    assert r.headers["location"].startswith("/home")
    assert settings.get(conn, "routine_enabled") == "0"
    assert onboarding.progress(conn, home.strategy) == (7, 7, True)
    assert client.get("/", follow_redirects=False).headers["location"] == "/home"
    home_page = client.get("/home").text
    assert 'data-key="step-' not in home_page and 'href="/start"' not in home_page
    # 送信の準備をあとでにしたので、送るときに要ることだけを知らせる
    assert "送るには、送信者情報と送信アドレスの登録が要ります" in home_page


def test_done_steps_follow_the_real_state(
    home: Paths, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(onboarding, "_strategy_done", lambda conn, d: True)
    settings.set_value(conn, "ai_tool", "claude")
    add_lead(conn, 1)
    setup_done(conn)
    done = {s["key"] for s in onboarding.steps(conn, home.strategy) if s["done"]}
    assert done == {"terms", "ai", "strategy", "collect", "sending"}


def test_people_already_sending_are_not_sent_back(
    home: Paths, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """はじめの準備ができる前から送っている人には、残りの手順を求めない。"""
    monkeypatch.setattr(onboarding, "_strategy_done", lambda conn, d: True)
    settings.set_value(conn, "ai_tool", "claude")
    draft = make_draft(conn)
    setup_done(conn)
    conn.execute(
        "INSERT INTO sends(draft_id, channel, result, strategy_version, sent_at)"
        " VALUES (?, 'email', 'sent', 1, '2026-01-01T00:00:00Z')",
        (draft["id"],),
    )
    assert onboarding.progress(conn, home.strategy)[2]


def test_nightly_buttons_match_the_current_state(
    client: TestClient, home: Paths, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """毎晩の準備は既定でオン。今の状態に合わせて「オンのまま使う／オフにする」と出す。"""
    for key in ("collect", "sending"):
        onboarding.skip(conn, key)
    settings.set_value(conn, "ai_tool", "claude")
    settings.set_value(conn, onboarding.MAIL_KEY, "1")
    monkeypatch.setattr(onboarding, "_strategy_done", lambda conn, d: True)
    assert now_key(conn, home) == "nightly"
    page = client.get("/start").text
    assert "今はオンです" in page and "オンのまま使う" in page and "オフにする" in page
    settings.set_value(conn, "routine_enabled", "0")
    page = client.get("/start").text
    assert "今はオフです" in page and "オンにする" in page and "オフのまま" in page


def test_nightly_on(client: TestClient, home: Paths, conn: sqlite3.Connection) -> None:
    settings.set_value(conn, "routine_enabled", "0")
    r = post(client, "/start/nightly", {"action": "on"})
    assert r.status_code == 303
    assert settings.get(conn, "routine_enabled") == "1"
    assert settings.get(conn, onboarding.NIGHTLY_KEY) == "1"


def test_sending_setup_starts_in_test_mode(client: TestClient, conn: sqlite3.Connection) -> None:
    """送信の準備で最初に保存すると試験になる（上限・送り方は既定のまま、あとで設定で変える）。"""
    page = client.get("/setup").text
    assert '<input type="hidden" name="test_mode" value="1">' in page
    assert "他の画面には進めません" not in page
    settings_page = client.get("/settings").text
    assert 'class="on" aria-pressed="true">試験' in settings_page
