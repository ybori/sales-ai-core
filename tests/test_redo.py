"""下書きの作り直し：1件ずつ1ボタンで・選んで・すべて選んで・今すぐ AI に頼む。"""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi.testclient import TestClient

from salesai import drafts, settings, strategy
from salesai.paths import Paths
from salesai.web import server
from tests.conftest import add_approved_draft, add_lead

TOKEN = "t"


def _draft(conn: sqlite3.Connection, n: int) -> dict[str, Any]:
    lead = add_lead(conn, n)
    return drafts.put_draft(
        conn,
        {"lead_id": lead["id"], "subject": f"件名{n}", "body": f"本文{n}です。"},
        strategy.Limits(40, 500),
    )


def _client(home: Paths) -> TestClient:
    return TestClient(server.create_app(home, token=TOKEN), base_url="http://127.0.0.1")


def test_redo_selected_skips_edited_and_not_waiting(conn: sqlite3.Connection) -> None:
    a, b, c = _draft(conn, 1), _draft(conn, 2), _draft(conn, 3)
    drafts.edit(conn, int(c["id"]), "直した件名", "人が直した本文", strategy.Limits(40, 500))
    approved = add_approved_draft(conn, 4)
    res = drafts.redo_selected(
        conn, [int(a["id"]), int(b["id"]), int(c["id"]), int(approved["id"]), 999, int(a["id"])]
    )
    assert res.asked == [a["id"], b["id"]] and res.edited == [c["id"]]
    assert res.other == [approved["id"], 999]
    assert drafts.get_draft(conn, int(a["id"]))["redo_comment"] == drafts.DEFAULT_REDO
    assert drafts.get_draft(conn, int(c["id"]))["status"] == "draft"  # 人が直した文面は残す
    res = drafts.redo_selected(conn, [int(b["id"])], "もっと短く")
    assert res.asked == [] and res.other == [b["id"]]  # もう頼んである


def test_queue_lets_you_pick_and_ask_at_once(home: Paths, conn: sqlite3.Connection) -> None:
    a, b, c = _draft(conn, 1), _draft(conn, 2), _draft(conn, 3)
    drafts.edit(conn, int(c["id"]), "直した件名", "人が直した本文", strategy.Limits(40, 500))
    client = _client(home)
    page = client.get("/queue").text
    assert "すべて選ぶ（3 件）" in page and 'form="redo-selected"' in page
    assert "この文面を作り直す" in page and "今すぐ AI に作り直してもらう" not in page
    r = client.post(
        "/drafts/redo_selected",
        data={"csrf_token": TOKEN, "ids": [a["id"], b["id"], c["id"]], "comment": "短く"},
        follow_redirects=False,
    )
    loc = r.headers["location"]
    assert r.status_code == 303 and loc.startswith("/queue?status=redo_requested")
    assert drafts.get_draft(conn, int(a["id"]))["redo_comment"] == "短く"
    assert drafts.get_draft(conn, int(c["id"]))["status"] == "draft"
    page = client.get(loc).text
    assert "2 件の作り直しを頼みました" in page and "人が直した 1 件は" in page
    assert "作り直しを頼んだ文面が 2 件あります" in page and "今すぐ AI に作り直してもらう" in page
    r = client.post("/drafts/redo_selected", data={"csrf_token": TOKEN}, follow_redirects=False)
    assert "error=" in r.headers["location"]
    r = client.post(
        "/drafts/redo_selected",
        data={"csrf_token": TOKEN, "ids": [c["id"]]},
        follow_redirects=False,
    )
    assert "error=" in r.headers["location"]  # 人が直した文面だけでは頼めない


def test_run_now_asks_the_ai_to_rewrite(home: Paths, conn: sqlite3.Connection) -> None:
    a = _draft(conn, 1)
    drafts.request_redo(conn, int(a["id"]))
    settings.set_value(conn, "ai_tool", "codex")
    page = _client(home).get("/queue?status=redo_requested").text
    assert (
        'name="task" value="draft"' in page and 'back" value="/queue?status=redo_requested' in page
    )
