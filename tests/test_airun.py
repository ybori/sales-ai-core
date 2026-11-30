"""AI の呼び出しと作業中の画面（#40、FR-16、T-25）。

本物の AI ツールの代わりに tests/fake/fake_ai.py を使う。
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from salesai import airun, aitools, settings
from salesai.errors import StateError
from salesai.paths import Paths
from salesai.web.server import create_app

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


def _calls(log: Path) -> list[dict[str, object]]:
    return [json.loads(x) for x in log.read_text("utf-8").splitlines()]


def test_t25_commands_allow_only_workspace_operations(tmp_path: Path) -> None:
    """T-25：AI ツールに許すのは、作業フォルダの salesai と閲覧と営業ロジックの編集だけ。"""
    claude = airun.build_command("claude", ["claude"], tmp_path)
    assert claude[claude.index("--permission-mode") + 1] == "dontAsk"
    allowed = claude[claude.index("--allowedTools") + 1].split(",")
    assert set(allowed) == set(airun.CLAUDE_ALLOWED)
    assert all(not a.startswith("Bash") or "salesai" in a for a in allowed)
    assert all("**" not in a or a.endswith("(profile/strategy/**)") for a in allowed)
    assert "--dangerously-skip-permissions" not in claude
    codex = airun.build_command("codex", ["codex"], tmp_path)
    assert codex[codex.index("--sandbox") + 1] == "workspace-write"
    assert codex[codex.index("-C") + 1] == str(tmp_path)
    assert 'approval_policy="never"' in codex
    assert "--dangerously-bypass-approvals-and-sandbox" not in codex
    prompt = airun.prompt_for("collect", "ホーム")
    for word in (
        "DB を直接読み書きしない",
        "下書きを承認しない",
        "パスワードを扱わない",
        "list-collect",
    ):
        assert word in prompt
    assert "「ホーム」の画面" in prompt


def test_describe_hides_contents() -> None:
    secret = './salesai lead add --data \'{"email": "info@example.jp"}\''
    assert airun.describe_command(secret) == "リードを登録（salesai lead add）"
    assert airun.describe_command("uv run salesai --json send --dry-run") == "送信（salesai send）"
    assert airun.describe_command("rm -rf /") == "コマンドを実行"
    assert airun.describe_command("./salesai 2>&1 | head") == "営業AI のコマンド"
    assert "example" not in airun.describe_command("./salesai report --account a@example.jp")


@pytest.mark.parametrize("tool", aitools.TOOLS)
def test_run_records_safe_events_and_result(
    tool: str, home: Paths, conn: sqlite3.Connection, fake: Path
) -> None:
    runner = airun.Runner(home.db, home.home)
    run_id = runner.start(tool, "collect", screen="ホーム")
    runner.wait(20)
    run = airun.get_run(conn, run_id)
    assert run is not None and run["status"] == "done", run
    texts = " ".join(e["text"] for e in run["events"])
    assert "今日の目標を確かめる" in texts and "リードを登録" in texts
    assert "example.jp" not in texts and "株式会社サンプル" not in texts  # 中身は出さない
    assert run["result"]  # AI の最後の報告は残す（画面では開いたときだけ見せる）
    prompt = next(c["prompt"] for c in _calls(fake) if "prompt" in c)
    assert "AGENTS.md" in str(prompt)
    with pytest.raises(StateError):
        runner.start("", "collect")
    with pytest.raises(StateError):
        runner.start(tool, "nope")
    with pytest.raises(StateError):
        runner.start(tool, "ask", question="  ")


@pytest.mark.parametrize("tool", aitools.TOOLS)
def test_usage_limit_is_explained(
    tool: str, home: Paths, conn: sqlite3.Connection, fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AI_MODE", "limit")
    runner = airun.Runner(home.db, home.home)
    run_id = runner.start(tool, "draft")
    runner.wait(20)
    run = airun.get_run(conn, run_id)
    assert run is not None and run["status"] == "failed"
    assert "利用枠の上限" in run["error"]


def test_stop_and_busy(
    home: Paths, conn: sqlite3.Connection, fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AI_MODE", "slow")
    runner = airun.Runner(home.db, home.home)
    run_id = runner.start("claude", "collect")
    with pytest.raises(StateError) as e:
        runner.start("claude", "draft")
    assert e.value.code == "ai_busy"
    end = time.monotonic() + 10
    while time.monotonic() < end and not runner.stop():
        time.sleep(0.1)
    runner.wait(20)
    run = airun.get_run(conn, run_id)
    assert run is not None and run["status"] == "stopped"
    # 管理画面が落ちたときに動いていた依頼は、起動時に止まったことにする
    conn.execute("UPDATE ai_runs SET status = 'running' WHERE id = ?", (run_id,))
    airun.mark_interrupted(conn)
    assert airun.get_run(conn, run_id)["status"] == "stopped"  # type: ignore[index]


def test_home_and_run_pages(home: Paths, conn: sqlite3.Connection, fake: Path) -> None:
    from salesai import accounts

    from .conftest import set_sender

    set_sender(conn)
    accounts.add_account(
        conn,
        address="me@sender.example",
        password="pw",
        host="smtp.example.jp",
        port=587,
        security="starttls",
    )
    client = TestClient(create_app(home, token="t"))
    page = client.get("/home")
    assert page.status_code == 200 and "AI ツールと接続" in page.text  # まだ接続していない
    settings.set_value(conn, "ai_tool", "codex")
    page = client.get("/home")
    assert "リストを集める" in page.text and "文面を作る" in page.text
    # 返信の確認は AI を使わずに行う（送信アドレスに IMAP がなければ0通）
    r = client.post("/replies/sync", data={"csrf_token": "t"}, follow_redirects=False)
    assert r.status_code == 303 and "msg=" in r.headers["location"]
    r = client.post(
        "/ai/run",
        data={"task": "collect", "screen": "ホーム", "csrf_token": "t"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"].startswith("/ai/runs/")
    client.app.state.ai_runner.wait(20)  # type: ignore[attr-defined]
    run_page = client.get(r.headers["location"])
    assert "終わりました" in run_page.text and "リードを登録" in run_page.text
    assert "info@example.jp" not in run_page.text
    assert client.get("/ai/runs/9999").status_code == 404
    bad = client.post(
        "/ai/run",
        data={"task": "nope", "csrf_token": "t", "back": "https://evil.example"},
        follow_redirects=False,
    )
    assert bad.headers["location"].startswith("/home?error=")


def test_ai_icon_on_every_page_sends_screen_context(
    home: Paths, conn: sqlite3.Connection, fake: Path
) -> None:
    """#41：どの画面でも右下のアイコンから、今の画面を添えて AI に頼める。"""
    from salesai import accounts

    from .conftest import set_sender

    set_sender(conn)
    accounts.add_account(
        conn,
        address="me@sender.example",
        password="pw",
        host="smtp.example.jp",
        port=587,
        security="starttls",
    )
    client = TestClient(create_app(home, token="t"))
    page = client.get("/leads")
    assert 'id="ai-fab-open"' in page.text and "AI ツールと接続" in page.text  # まだ接続していない
    settings.set_value(conn, "ai_tool", "claude")
    for path in ("/home", "/queue", "/leads", "/report", "/settings", "/templates", "/history"):
        body = client.get(path).text
        assert 'id="aihelp"' in body and "/ai/help/part" in body, path  # その場で話せる会話
        assert f"（{path}" in body, path  # 今の画面を添える
    # 前の形（/ai/run の ask）で送っても、読むだけの会話になり、元の画面に戻る
    r = client.post(
        "/ai/run",
        data={
            "task": "ask",
            "screen": "リスト（/leads）",
            "question": "この画面の見方を教えて",
            "back": "/leads",
            "csrf_token": "t",
        },
        follow_redirects=False,
    )
    assert r.headers["location"] == "/leads?ai=open"
    client.app.state.ai_runner.wait(20)  # type: ignore[attr-defined]
    part = client.get("/ai/help/part").text
    assert "この画面の見方を教えて" in part and "案は3つです" in part
    prompt = [json.loads(x) for x in fake.read_text("utf-8").splitlines() if '"prompt"' in x][-1]
    assert "「リスト（/leads）」の画面" in prompt["prompt"]
    empty = client.post(
        "/ai/run",
        data={"task": "ask", "question": " ", "back": "/leads", "csrf_token": "t"},
        follow_redirects=False,
    )
    assert empty.headers["location"].startswith("/leads?error=")


def test_codex_file_changes_are_labelled_by_place() -> None:
    strat = {
        "type": "item.completed",
        "item": {"type": "file_change", "changes": [{"path": "/w/profile/strategy/messaging.md"}]},
    }
    other = {
        "type": "item.completed",
        "item": {"type": "file_change", "changes": [{"path": "/w/tmp/lead.json"}]},
    }
    assert airun.parse_line("codex", json.dumps(strat)).events == ["営業ロジックを編集"]
    assert airun.parse_line("codex", json.dumps(other)).events == ["作業用のファイルを書く"]
