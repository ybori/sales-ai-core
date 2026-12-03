"""文面を作る前に必要な設定（送信者の名前・住所・連絡先と、提供サービス）。"""

from __future__ import annotations

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from salesai import cli, readiness, settings
from salesai.paths import Paths
from salesai.web import server
from tests.conftest import add_lead

pytestmark = pytest.mark.real_readiness

SERVICES = "## 提供サービス\n- ホームページ制作（30万円〜）\n"


def _fill_services(home: Paths) -> None:
    path = home.strategy / "messaging.md"
    text = path.read_text(encoding="utf-8")
    start = text.index("## 提供サービス")
    end = text.index("## 使える実績")
    path.write_text(text[:start] + SERVICES + "\n" + text[end:], encoding="utf-8")


def _ready(conn: sqlite3.Connection, home: Paths) -> None:
    for k, v in {
        "sender_name": "山田 太郎",
        "sender_address": "東京都千代田区丸の内1-2-3",
        "sender_contact": "03-1234-5678",
    }.items():
        settings.set_value(conn, k, v)
    _fill_services(home)


def test_blockers_list_what_to_fill(home: Paths, conn: sqlite3.Connection) -> None:
    missing = readiness.draft_blockers(conn, home.strategy)
    texts = " / ".join(m.text for m in missing)
    assert "送信者名が空" in texts and "住所が空" in texts and "提供サービス" in texts
    assert "会社名" not in texts  # 会社名（屋号）は任意
    assert {m.href for m in missing} == {"/settings#sender", "/strategy"}
    _ready(conn, home)
    assert readiness.draft_blockers(conn, home.strategy) == []


def test_draft_put_and_guide_wait_for_the_setup(
    home: Paths, conn: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    lead = add_lead(conn, 1)
    data = json.dumps({"lead_id": lead["id"], "subject": "件名", "body": "本文です。"})
    assert cli.main(["--home", str(home.home), "--json", "draft", "put", "--data", data]) != 0
    out = json.loads(capsys.readouterr().out)
    assert out["error"]["code"] == "not_ready_for_drafts" and "提供サービス" in out["error"]["hint"]
    assert cli.main(["--home", str(home.home), "--json", "draft", "guide"]) == 0
    guide = json.loads(capsys.readouterr().out)["data"]
    assert guide["ready"] is False and "文面は作らない" in guide["guide"]
    _ready(conn, home)
    assert cli.main(["--home", str(home.home), "--json", "draft", "guide"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["ready"] is True


def test_screens_show_what_is_missing(home: Paths, conn: sqlite3.Connection) -> None:
    settings.set_value(conn, "ai_tool", "codex")
    client = TestClient(server.create_app(home, token="t"), base_url="http://127.0.0.1")
    page = client.get("/home").text
    assert "文面を作るには、先に次を入れてください" in page and 'href="/strategy"' in page
    r = client.post(
        "/ai/run",
        data={"csrf_token": "t", "task": "draft", "back": "/home"},
        follow_redirects=False,
    )
    assert "error=" in r.headers["location"]  # AI に頼まない
    assert conn.execute("SELECT COUNT(*) FROM ai_runs").fetchone()[0] == 0
    assert "AI は文面を作りません" in client.get("/queue").text
    _ready(conn, home)
    assert "文面を作るには、先に次を入れてください" not in client.get("/home").text


def test_list_page_opens_reset_with_the_list_chosen(home: Paths, conn: sqlite3.Connection) -> None:
    client = TestClient(server.create_app(home, token="t"), base_url="http://127.0.0.1")
    assert "リストを消す" not in client.get("/leads").text  # まだ何もない
    add_lead(conn, 1)
    assert 'href="/settings/reset?scope=leads"' in client.get("/leads").text
    page = client.get("/settings/reset?scope=leads").text
    assert 'value="leads" checked' in page and 'value="strategy" checked' not in page
