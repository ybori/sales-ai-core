"""AI の作業の進み具合：本当の数で進むバーと、言い換えた「今していること」。"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from salesai import aitools, progress
from salesai.paths import Paths
from salesai.web.server import create_app
from tests.test_navigation import _ready, _run

FAKE = Path(__file__).parent / "fake" / "fake_ai.py"


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    log = tmp_path / "ai.log"
    for tool in aitools.TOOLS:
        monkeypatch.setenv(
            aitools.CMD_ENV.format(tool.upper()), json.dumps([sys.executable, str(FAKE)])
        )
    monkeypatch.setenv("FAKE_AI_LOG", str(log))
    return log


def test_goal_is_kept_when_collecting_starts(
    home: Paths, conn: sqlite3.Connection, fake: Path
) -> None:
    _ready(conn)
    client = TestClient(create_app(home, token="t"))
    r = client.post("/ai/run", data={"task": "collect", "csrf_token": "t"}, follow_redirects=False)
    run_id = int(r.headers["location"].rsplit("/", 1)[1])
    client.app.state.ai_runner.wait(20)  # type: ignore[attr-defined]
    row = conn.execute("SELECT goal, goal_note FROM ai_runs WHERE id = ?", (run_id,)).fetchone()
    assert row["goal"] > 0 and "今日の目標：送信対象を" in row["goal_note"]
    page = client.get(f"/ai/runs/{run_id}").text
    assert f"/ {row['goal']} 件" in page and row["goal_note"] in page
    assert 'role="progressbar"' in page and "詳しい記録" in page
    # レポートは件数で数えない
    r = client.post("/ai/run", data={"task": "report", "csrf_token": "t"}, follow_redirects=False)
    rid = int(r.headers["location"].rsplit("/", 1)[1])
    client.app.state.ai_runner.wait(20)  # type: ignore[attr-defined]
    row = conn.execute("SELECT goal FROM ai_runs WHERE id = ?", (rid,)).fetchone()
    assert row["goal"] == 0


def test_bar_counts_real_results(home: Paths, conn: sqlite3.Connection) -> None:
    from tests.conftest import add_lead

    _ready(conn)
    run_id = _run(conn, "collect", "running")
    with conn:
        conn.execute(
            "UPDATE ai_runs SET goal = 4, goal_note = '今日の目標：送信対象を 4 件' WHERE id = ?",
            (run_id,),
        )
        conn.execute(
            "INSERT INTO ai_run_events(run_id, at, text) VALUES (?, '2026-11-30T00:00:00+00:00',"
            " '営業AI のコマンド（salesai lead precheck）')",
            (run_id,),
        )
    add_lead(conn, 1)
    client = TestClient(create_app(home, token="t"))
    page = client.get(f"/ai/runs/{run_id}/part").text
    assert "1 <small>/ 4 件</small>" in page and 'style="width: 25%"' in page
    assert "サイトを確かめています（1 社目）" in page
    assert "調べた <b>1</b> 社" in page and "止める" in page


def test_activity_and_view_wording() -> None:
    assert progress.activity("営業AI のコマンド（salesai lead add）") == "リストに登録しています"
    assert progress.activity("Web を検索") == "Web で探しています"
    assert progress.activity("なにか") == "作業しています"
    run = {
        "task": "report",
        "status": "error",
        "error": "利用上限に達しました",
        "started_at": "2026-11-30T00:00:00+00:00",
        "finished_at": "2026-11-30T00:01:05+00:00",
        "events": [],
    }
    out = {"sendable": 0, "drafts": 0, "leads": 0, "rejects": 0, "summary": ""}
    v = progress.view(run, out, "2026-11-30T00:02:00+00:00")
    assert not v["counted"] and v["elapsed"] == "1:05"
    assert v["now"].startswith("利用上限に達しました") and "できた分は残っています" in v["now"]


def test_finished_below_goal_says_so() -> None:
    run = {
        "task": "collect",
        "status": "done",
        "goal": 12,
        "events": [],
        "started_at": "2026-11-30T00:00:00+00:00",
        "finished_at": "2026-11-30T00:10:00+00:00",
    }
    out = {"sendable": 5, "drafts": 0, "leads": 7, "rejects": 3, "summary": "登録 7（送信対象 5）"}
    v = progress.view(run, out, "2026-11-30T00:11:00+00:00")
    assert v["percent"] == 42 and "届きませんでした" in v["now"]
    out["sendable"] = 12
    v = progress.view(run, out, "2026-11-30T00:11:00+00:00")
    assert v["percent"] == 100 and "届きませんでした" not in v["now"]


def test_draft_goal_is_capped_by_leads_that_can_get_one(conn: sqlite3.Connection) -> None:
    """送れる枠より相手が少ないときは、作れる相手の数を目標にする（バーが半分で終わらない）。"""
    from datetime import UTC, datetime

    from salesai import drafts, strategy
    from tests.conftest import add_lead

    _ready(conn)
    now = datetime(2026, 12, 1, 1, 0, tzinfo=UTC)
    first = add_lead(conn, 1)
    for n in (2, 3):
        add_lead(conn, n)
    goal, note = progress.goal_for(conn, "draft", now)
    assert goal == 3 and "文面を作れる相手 3 件" in note and "先にリストを集めます" in note
    drafts.put_draft(
        conn, {"lead_id": first["id"], "subject": "件名", "body": "本文"}, strategy.Limits(20, 100)
    )
    goal, note = progress.goal_for(conn, "draft", now)
    assert goal == 2 and "まだ送っていない下書き 1 件" in note
