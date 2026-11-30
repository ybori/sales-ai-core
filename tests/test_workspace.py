"""作業フォルダの中だけで動かす（NFR-11、NFR-12、T-23）。"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from salesai import cli, workspace
from salesai.errors import StateError
from salesai.paths import Paths

ROOT = Path(__file__).resolve().parents[1]


def test_apply_env_uses_workspace_browsers(tmp_path: Path) -> None:
    env: dict[str, str] = {}
    workspace.apply_env(tmp_path, env)
    assert "PLAYWRIGHT_BROWSERS_PATH" not in env  # 入れていなければ、以前の場所のまま
    workspace.browsers_dir(tmp_path).mkdir(parents=True)
    workspace.apply_env(tmp_path, env)
    assert env["PLAYWRIGHT_BROWSERS_PATH"] == str(tmp_path / ".tools" / "browsers")
    env2 = {"PLAYWRIGHT_BROWSERS_PATH": "/custom"}
    workspace.apply_env(tmp_path, env2)
    assert env2["PLAYWRIGHT_BROWSERS_PATH"] == "/custom"  # 指定済みなら変えない


def test_browser_install_goes_into_the_workspace(
    home: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, Any]] = []

    def fake_run(args: list[str], env: dict[str, str], check: bool) -> Any:
        calls.append({"args": args, "env": env})
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    monkeypatch.setattr(subprocess, "run", fake_run)
    data, _ = cli.cmd_browser_install(None, home)  # type: ignore[arg-type]
    target = home.home / ".tools" / "browsers"
    assert data["path"] == str(target) and target.is_dir()
    assert calls[0]["args"][1:] == ["-m", "playwright", "install", "--only-shell", "chromium"]
    assert calls[0]["env"]["PLAYWRIGHT_BROWSERS_PATH"] == str(target)

    def failing(args: list[str], env: dict[str, str], check: bool) -> Any:
        return subprocess.CompletedProcess(args, 1)

    monkeypatch.setattr(subprocess, "run", failing)
    with pytest.raises(StateError) as e:
        cli.cmd_browser_install(None, home)  # type: ignore[arg-type]
    assert e.value.code == "browser_install_failed"


def test_doctor_finds_workspace_browser(home: Paths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SALESAI_CHROMIUM_PATH", raising=False)
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    monkeypatch.setattr(Path, "home", lambda: home.home / "fake-home")
    (home.home / ".tools" / "browsers" / "chromium-1").mkdir(parents=True)
    assert cli._browser_check() == (True, "Chromium あり")


def test_scripts_stay_inside_the_folder() -> None:
    """導入・起動の手順が、Git を求めず、PATH やシェルの設定を書き換えない（NFR-11、NFR-12）。"""
    sh = (ROOT / "scripts" / "install.sh").read_text("utf-8")
    ps = (ROOT / "scripts" / "install.ps1").read_text("utf-8")
    mac = (ROOT / "はじめる-Mac.command").read_text("utf-8")
    start = (ROOT / "scripts" / "start.ps1").read_text("utf-8")
    for text in (sh, ps, mac, start):
        assert "command -v git" not in text and "Get-Command git" not in text
        assert "xcode-select" not in text
    for text in (sh, ps):
        assert "UV_UNMANAGED_INSTALL" in text  # uv を .tools/bin に入れ、PATH を変えない
        # PC に元からある uv は使わない（Apple シリコンの Mac で Intel 用の uv が使われた）
        assert "command -v uv" not in text and "Get-Command uv" not in text
        assert "salesai browser install" in text and "playwright install" not in text
    assert ". scripts/env.sh" in sh and ". scripts/env.sh" in mac
    assert "env.ps1" in ps and "env.ps1" in start
    env_sh = (ROOT / "scripts" / "env.sh").read_text("utf-8")
    env_ps = (ROOT / "scripts" / "env.ps1").read_text("utf-8")
    for var in (
        "UV_CACHE_DIR",
        "UV_PYTHON_INSTALL_DIR",
        "UV_PYTHON_BIN_DIR",
        "UV_TOOL_DIR",
        "UV_TOOL_BIN_DIR",
        "PLAYWRIGHT_BROWSERS_PATH",
    ):
        assert var in env_sh and var in env_ps
        assert var in (ROOT / "salesai.cmd").read_text("utf-8")
    # 利用者の PC では開発用の道具を入れず、uv が .tools に入れた Python だけを使う
    # （Windows の実機で、
    # 元からある Python が使われ、検査・テストの道具まで入ったため）
    for var in ("UV_NO_DEV", "UV_MANAGED_PYTHON", "UV_PYTHON"):
        assert var in env_sh and var in env_ps, var
        assert var in (ROOT / "salesai.cmd").read_text("utf-8"), var
        assert var in (ROOT / "scripts" / "auto_update.py").read_text("utf-8"), var
    # Windows PowerShell 5.1 では、"Stop" のままコマンドのエラー出力を捨てると止まる（実機で起きた）
    for name in ("install.ps1", "update.ps1"):
        text = (ROOT / "scripts" / name).read_text("utf-8-sig")
        stop = True
        for line in text.splitlines():
            code = line.split("#", 1)[0]
            if "$ErrorActionPreference" in code:
                stop = '"Stop"' in code
            if stop and re.search(r"(\*|2)>\s*\$null|2>&1", code):
                raise AssertionError(f"{name}: {line.strip()}")
    assert "HOME" not in env_sh.replace("SALESAI_TOOLS", "")
    assert 'cache-dir = ".tools/uv-cache"' in (ROOT / "pyproject.toml").read_text("utf-8")


@pytest.mark.skipif(
    os.name == "nt", reason="sh で確かめる（Windows は salesai.cmd を静的に確かめる）"
)
def test_env_sh_points_everything_into_tools(tmp_path: Path) -> None:
    out = subprocess.run(
        ["sh", "-c", ". scripts/env.sh && env"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        env={"PATH": "/usr/bin:/bin", "SALESAI_ROOT": str(tmp_path)},
    ).stdout
    env = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    tools = str(tmp_path / ".tools")
    for var in ("UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR", "UV_TOOL_DIR", "PLAYWRIGHT_BROWSERS_PATH"):
        assert env[var].startswith(tools), var
    assert env["PATH"].split(":")[0] == f"{tools}/bin"
    assert os.access(ROOT / "salesai", os.X_OK)


def test_t23_init_does_not_write_outside_the_folder(
    home: Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """T-23（一部）：初期設定で、作業フォルダの外（ホーム）に何も書かない。"""
    fake_home = tmp_path / "fake-home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    assert cli.main(["init"]) == 0
    capsys.readouterr()
    assert list(fake_home.rglob("*")) == []
    assert (home.home / "data" / "salesai.db").is_file()


def test_pid_alive_and_watch_app() -> None:
    import os
    import subprocess
    import sys
    import threading

    from salesai import workspace

    assert workspace.pid_alive(os.getpid())
    assert not workspace.pid_alive(0)
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    assert not workspace.pid_alive(child.pid)
    # アプリから起動されていなければ見張らない
    assert workspace.watch_app(lambda: None, environ={}) is None
    gone = threading.Event()
    t = workspace.watch_app(
        gone.set, environ={workspace.APP_PID_ENV: str(child.pid)}, interval=0.01
    )
    assert t is not None
    assert gone.wait(5)
