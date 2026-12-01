"""AI ツールとの接続（#39、FR-15）。本物の AI ツールの代わりに tests/fake/fake_ai.py を使う。"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from salesai import aitools, settings
from salesai.paths import Paths
from salesai.web.server import create_app

FAKE = Path(__file__).parent / "fake" / "fake_ai.py"


@pytest.fixture
def fake_tools(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    log = tmp_path / "ai.log"
    for tool in aitools.TOOLS:
        monkeypatch.setenv(
            aitools.CMD_ENV.format(tool.upper()), json.dumps([sys.executable, str(FAKE)])
        )
    monkeypatch.setenv("FAKE_AI_LOG", str(log))
    return log


def test_status_reports_install_and_login(
    fake_tools: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for tool in aitools.TOOLS:
        st = aitools.status(tool)
        assert st.installed and st.version == "9.9.9 (fake)" and not st.logged_in
    monkeypatch.setenv("FAKE_AI_LOGGED_IN", "1")
    assert all(aitools.status(t).logged_in for t in aitools.TOOLS)


def test_missing_tool(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv(aitools.CMD_ENV.format("CLAUDE"), raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert aitools.find("claude", home=tmp_path) is None
    st = aitools.status("claude", home=tmp_path)
    assert not st.installed and st.detail == "入っていません"
    # PATH が短くても、よく入る場所から見つける
    bin_dir = tmp_path / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    exe = bin_dir / "claude"
    exe.write_text("#!/bin/sh\n", "utf-8")
    exe.chmod(0o755)
    if sys.platform != "win32":
        assert aitools.find("claude", home=tmp_path) == [str(exe)]
        env = aitools.tool_env([str(exe)])
        assert env["PATH"].startswith(str(bin_dir))


def test_install_commands_use_official_methods(monkeypatch: pytest.MonkeyPatch) -> None:
    mac = aitools.install_command("claude", "darwin")
    win = aitools.install_command("claude", "win32")
    assert mac is not None and "https://claude.ai/install.sh" in mac[-1]
    assert win is not None and "https://claude.ai/install.ps1" in win[-1]
    # Codex は npm や Homebrew がなくても、公式のパッケージを作業フォルダに入れる
    monkeypatch.setattr(aitools.shutil, "which", lambda name: None)
    assert aitools.install_command("codex", "win32") == [
        aitools.sys.executable,
        "-m",
        "salesai.codexinstall",
    ]
    from salesai import codexinstall

    monkeypatch.setattr(codexinstall, "target", lambda: None)
    assert aitools.install_command("codex", "win32") is None
    assert aitools.login_args("claude") == ["auth", "login", "--claudeai"]
    assert aitools.login_args("codex") == ["login"]


def test_setting_accepts_only_known_tools(conn: sqlite3.Connection) -> None:
    from salesai.errors import ValidationError

    settings.set_value(conn, "ai_tool", "codex")
    assert settings.get(conn, "ai_tool") == "codex"
    with pytest.raises(ValidationError):
        settings.set_value(conn, "ai_tool", "other")


def _wait(client: TestClient, *texts: str, timeout: float = 10) -> str:
    end = time.monotonic() + timeout
    body = ""
    while time.monotonic() < end:
        body = client.get("/ai/job").text
        if all(t in body for t in texts):
            return body
        time.sleep(0.1)
    raise AssertionError(body)


def test_connect_page_login_and_check(
    home: Paths, conn: sqlite3.Connection, fake_tools: Path
) -> None:
    client = TestClient(create_app(home, token="t"))
    page = client.get("/ai")
    assert page.status_code == 200 and "Claude Code" in page.text and "Codex" in page.text
    assert "ブラウザでログイン" in page.text

    r = client.post(
        "/ai/select", data={"tool": "claude", "csrf_token": "t"}, follow_redirects=False
    )
    assert r.status_code == 303 and settings.get(conn, "ai_tool") == "claude"
    bad = client.post(
        "/ai/select", data={"tool": "evil", "csrf_token": "t"}, follow_redirects=False
    )
    assert "error=" in bad.headers["location"]

    # ログイン：AI ツール自身がブラウザを開く。コードを求められたら画面から渡せる
    client.post("/ai/login", data={"tool": "claude", "csrf_token": "t"})
    body = _wait(client, "Paste code here")
    assert 'href="https://example.com/oauth?state=x"' in body
    hx = {"HX-Request": "true"}
    assert "HX-Refresh" not in client.get("/ai/job", headers=hx).headers  # 動いているあいだ
    client.post("/ai/job/input", data={"text": "abc123", "csrf_token": "t"})
    _wait(client, "code received: 6 chars", "終わりました")
    # 終わったら画面全体を読み直し、ログインの状態やボタンを新しくする
    assert client.get("/ai/job", headers=hx).headers.get("HX-Refresh") == "true"

    client.post("/ai/check", data={"tool": "codex", "csrf_token": "t"})
    _wait(client, "Codex の接続を確かめています", "終わりました")
    calls = [json.loads(x) for x in fake_tools.read_text("utf-8").splitlines()]
    check = next(c for c in calls if c["args"][:1] == ["exec"])
    assert "--sandbox" in check["args"] and "read-only" in check["args"]
    assert Path(check["cwd"]).resolve() == home.home.resolve()


def test_install_output_is_folded_unless_it_failed() -> None:
    """入れるときの細かな出力は畳んでおき、うまくいかなかったときだけ開く。ログインの出力は出す。"""
    from jinja2 import Environment, FileSystemLoader

    from salesai.web import server

    env = Environment(
        loader=FileSystemLoader(Path(server.__file__).parent / "templates"), autoescape=True
    )
    env.filters["linkify"] = lambda s: s
    tpl = env.get_template("_ai_job.html")
    lines = ["added 120 packages in 3s"]
    job = {"label": "Codex を入れています", "running": False, "returncode": 0, "lines": lines}
    html = tpl.render(job=job)
    assert "<details >" in html and "詳しい記録" in html and "コードを貼り付け" not in html
    html = tpl.render(job={**job, "returncode": 1})
    assert "<details open>" in html
    login = {
        "label": "Codex にログインしています",
        "running": True,
        "returncode": None,
        "lines": lines,
    }
    html = tpl.render(job=login)
    assert "<details" not in html and "added 120 packages" in html and "コードを貼り付け" in html


def test_app_state_tells_the_app_when_it_may_restart(home: Paths, conn: sqlite3.Connection) -> None:
    """アプリは、作業の途中で自分を入れ替えないよう、ここで確かめる。"""
    client = TestClient(create_app(home, token="t"))
    out = client.get("/app/state").json()
    assert out == {"busy": False, "doing": [], "auto_update": True}
    settings.set_value(conn, "auto_update", "0")
    client.app.state.send_job.running = True  # type: ignore[attr-defined]
    out = client.get("/app/state").json()
    assert out == {"busy": True, "doing": ["送信"], "auto_update": False}
