"""2つの AI ツールの併用：使っている方の利用枠が上限に達したら、もう片方が引き継ぐ。"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from salesai import airun, aitools, routine, settings
from salesai.clock import iso
from salesai.errors import ValidationError
from salesai.paths import Paths
from salesai.web.server import create_app
from tests.conftest import FakeClock

FAKE = Path(__file__).parent / "fake" / "fake_ai.py"


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    log = tmp_path / "ai.log"
    for tool in aitools.TOOLS:
        monkeypatch.setenv(
            aitools.CMD_ENV.format(tool.upper()), json.dumps([sys.executable, str(FAKE)])
        )
    monkeypatch.setenv("FAKE_AI_LOG", str(log))
    monkeypatch.setenv("FAKE_AI_LIMIT_TOOL", "codex")
    return log


def _asked(log: Path) -> list[str]:
    calls = [json.loads(x) for x in log.read_text("utf-8").splitlines()]
    return ["codex" if c["args"][:1] == ["exec"] else "claude" for c in calls if "args" in c]


def test_without_backup_the_limit_stops_the_work(
    home: Paths, conn: sqlite3.Connection, fake: Path
) -> None:
    runner = airun.Runner(home.db, home.home)
    run_id = runner.start("codex", "draft")
    runner.wait(20)
    run = airun.get_run(conn, run_id)
    assert run is not None and run["status"] == "failed" and "利用枠の上限" in run["error"]
    assert _asked(fake) == ["codex"]


def test_with_backup_the_other_tool_continues(
    home: Paths, conn: sqlite3.Connection, fake: Path
) -> None:
    settings.set_value(conn, "ai_backup", "1")
    runner = airun.Runner(home.db, home.home)
    run_id = runner.start("codex", "draft")
    runner.wait(20)
    run = airun.get_run(conn, run_id)
    assert run is not None and run["status"] == "done" and run["error"] == ""
    assert run["tool"] == "claude"  # 引き継いだ AI ツールを記録する
    assert any("Claude Code に引き継いで続けます" in e["text"] for e in run["events"])
    assert _asked(fake) == ["codex", "claude"]
    prompts = [
        json.loads(x)["prompt"] for x in fake.read_text("utf-8").splitlines() if "prompt" in x
    ]
    assert prompts[0] == prompts[1]  # 同じ依頼を頼み直す


def test_backup_hands_over_only_once(
    home: Paths, conn: sqlite3.Connection, fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AI_MODE", "limit")  # 両方とも上限
    settings.set_value(conn, "ai_backup", "1")
    runner = airun.Runner(home.db, home.home)
    run_id = runner.start("codex", "draft")
    runner.wait(20)
    run = airun.get_run(conn, run_id)
    assert run is not None and run["status"] == "failed"
    assert _asked(fake) == ["codex", "claude"]


def test_conversations_are_not_handed_over(
    home: Paths, conn: sqlite3.Connection, fake: Path
) -> None:
    settings.set_value(conn, "ai_backup", "1")
    runner = airun.Runner(home.db, home.home)
    run_id = runner.start("codex", "chat", prompt="続きです", resume="fake-thread-1")
    runner.wait(20)
    assert airun.get_run(conn, run_id)["status"] == "failed"  # type: ignore[index]
    assert _asked(fake) == ["codex"]


def test_unfinished_routine_is_closed_before_handing_over(conn: sqlite3.Connection) -> None:
    clock = FakeClock()
    since = iso(clock())
    clock.advance(seconds=5)
    started = routine.start(conn, "night", clock())
    conn.commit()
    airun._close_routines(conn, since, clock)
    row = conn.execute(
        "SELECT status, summary FROM routine_runs WHERE id = ?", (started["run_id"],)
    ).fetchone()
    assert row[0] == "stopped" and "引き継ぎました" in row[1]
    # 引き継いだ AI が、夜の作業を始め直せる
    assert routine.start(conn, "night", clock())["run"] is True


def test_backup_setting_and_screen(
    home: Paths, conn: sqlite3.Connection, fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValidationError):
        settings.set_value(conn, "ai_backup", "yes")
    assert airun.backup_tool(conn, "codex") == ""
    client = TestClient(create_app(home, token="t"))
    settings.set_value(conn, "ai_tool", "codex")
    # もう片方にログインしていないと、併用できない
    r = client.post("/ai/backup", data={"on": "1", "csrf_token": "t"}, follow_redirects=False)
    assert "error=" in r.headers["location"] and settings.get(conn, "ai_backup") == "0"
    monkeypatch.setenv("FAKE_AI_LOGGED_IN", "1")
    page = client.get("/ai").text
    assert "2つを併用する" in page and "Claude Code も併用する" in page
    r = client.post("/ai/backup", data={"on": "1", "csrf_token": "t"}, follow_redirects=False)
    assert "error=" not in r.headers["location"] and settings.get(conn, "ai_backup") == "1"
    assert airun.backup_tool(conn, "codex") == "claude"
    assert airun.backup_tool(conn, "claude") == "codex"  # どちらを使っていても、もう片方が予備
    page = client.get("/ai").text
    assert "併用中" in page and "併用をやめる" in page
    client.post("/ai/backup", data={"on": "0", "csrf_token": "t"})
    assert settings.get(conn, "ai_backup") == "0"
