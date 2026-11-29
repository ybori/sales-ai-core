"""AI ツール（Claude Code・Codex のコマンド版）とのつなぎ（FR-15、開発ドキュメント 3.13）。

利用者の PC に入っている AI ツールを探し、ログインの状態を確かめ、入っていなければ各社の公式の方法で
入れる（Codex は公式のパッケージを作業フォルダに入れる。codexinstall.py）。
ログインは AI ツール自身がブラウザで行う。営業AI はパスワードもトークンも扱わない。
AI の API は呼ばない（NFR-01）。AI ツールのコマンドを、利用者のサブスクのまま裏で動かすだけ。
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

TOOLS = ("claude", "codex")
LABELS = {"claude": "Claude Code", "codex": "Codex"}
#: 公式の案内（導入の方法・料金・利用規約）
DOCS = {
    "claude": "https://docs.claude.com/ja/docs/claude-code/setup",
    "codex": "https://developers.openai.com/codex/cli",
}
#: テストで AI ツールの代わりを使うための環境変数（JSON の配列でコマンドを渡す）
CMD_ENV = "SALESAI_AI_CMD_{}"


@dataclass(frozen=True)
class Status:
    tool: str
    label: str
    path: str
    version: str
    logged_in: bool
    detail: str

    @property
    def installed(self) -> bool:
        return bool(self.path)


def _candidates(tool: str, home: Path) -> list[Path]:
    """PATH が短いとき（アプリから起動したとき）にも見つかるように、よく入る場所を探す。"""
    exe = f"{tool}.cmd" if os.name == "nt" else tool
    places = [
        home / ".local" / "bin" / tool,
        home / ".claude" / "local" / tool,
        Path("/opt/homebrew/bin") / tool,
        Path("/usr/local/bin") / tool,
        home / ".npm-global" / "bin" / tool,
        home / ".volta" / "bin" / tool,
    ]
    if os.name == "nt":
        appdata = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
        places = [
            appdata / "npm" / exe,
            home / ".local" / "bin" / f"{tool}.exe",
            home / ".claude" / "local" / f"{tool}.exe",
            *places,
        ]
    places += [
        Path(p)
        for p in sorted(glob.glob(str(home / ".nvm" / "versions" / "node" / "*" / "bin" / tool)))
    ]
    return places


def find(tool: str, home: Path | None = None, workspace: Path | None = None) -> list[str] | None:
    """AI ツールのコマンドを探す。見つからなければ None。"""
    override = os.environ.get(CMD_ENV.format(tool.upper()))
    if override:
        cmd = json.loads(override)
        return [str(c) for c in cmd]
    found = shutil.which(tool)
    if found:
        return [found]
    if tool == "codex":
        # 管理画面の「入れる」で、作業フォルダの .tools/codex に入れたもの
        from salesai import codexinstall
        from salesai.paths import get_paths

        local = codexinstall.installed_command(workspace or get_paths(None).home)
        if local is not None:
            return [str(local)]
    for place in _candidates(tool, home or Path.home()):
        if place.is_file() and os.access(place, os.X_OK):
            return [str(place)]
    return None


def tool_env(cmd: list[str]) -> dict[str, str]:
    """AI ツールを動かすときの環境。ツールの置き場所（node など）を PATH の前に足す。

    変えるのはこの処理の中の PATH だけ（シェルの設定は変えない）。
    """
    env = dict(os.environ)
    base = Path(cmd[-1] if len(cmd) == 1 else cmd[0]).parent
    if base.is_dir():
        env["PATH"] = str(base) + os.pathsep + env.get("PATH", "")
        # 作業フォルダに入れた Codex は、検索に使う rg を codex-path/ に持っている
        extra = base.parent / "codex-path"
        if base.name == "bin" and extra.is_dir():
            env["PATH"] = str(extra) + os.pathsep + env["PATH"]
    env.setdefault("PYTHONUTF8", "1")
    return env


def _run(cmd: list[str], *args: str, timeout: float = 20) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*cmd, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=tool_env(cmd),
        stdin=subprocess.DEVNULL,
        check=False,
    )


def status(tool: str, home: Path | None = None, workspace: Path | None = None) -> Status:
    """入っているか・版・ログインしているか。"""
    label = LABELS[tool]
    cmd = find(tool, home, workspace)
    if cmd is None:
        return Status(tool, label, "", "", False, "入っていません")
    try:
        ver = _run(cmd, "--version").stdout.strip().splitlines()
        version = ver[0] if ver else ""
        if tool == "claude":
            res = _run(cmd, "auth", "status", "--json")
            try:
                logged_in = bool(json.loads(res.stdout or "{}").get("loggedIn"))
            except json.JSONDecodeError:
                logged_in = False
        else:
            res = _run(cmd, "login", "status")
            logged_in = res.returncode == 0 and "logged in" in (res.stdout + res.stderr).lower()
    except (OSError, subprocess.TimeoutExpired) as e:
        return Status(
            tool, label, " ".join(cmd), "", False, f"確かめられませんでした（{type(e).__name__}）"
        )
    detail = "ログインしています" if logged_in else "ログインしていません"
    return Status(tool, label, " ".join(cmd), version, logged_in, detail)


def install_command(tool: str, platform: str = sys.platform) -> list[str] | None:
    """各社の公式の方法で入れるコマンド。自動で入れられないときは None（公式の案内を開く）。"""
    windows = platform.startswith("win")
    if tool == "claude":
        if windows:
            return [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                "irm https://claude.ai/install.ps1 | iex",
            ]
        return ["bash", "-c", "curl -fsSL https://claude.ai/install.sh | bash"]
    # Codex は、公式のパッケージを作業フォルダの .tools/codex に入れる
    # （npm や Homebrew がなくてよい。PATH やシェルの設定を変えない）。
    # この PC に合うパッケージがなければ None
    from salesai import codexinstall

    if codexinstall.target() is None:
        return None
    return [sys.executable, "-m", "salesai.codexinstall"]


def login_args(tool: str) -> list[str]:
    """ブラウザでログインする（AI ツール自身が各社のページを開く）。"""
    return ["auth", "login", "--claudeai"] if tool == "claude" else ["login"]
