"""営業AI の自動更新（毎日の定期実行の最初に呼ぶ）。人がいなくても安全に終わるようにする。

    uv run --no-project python scripts/auto_update.py

取得のしかたは、フォルダの種類で変わる。

- **公開リリースから**（ZIP やアプリで入れたフォルダ。Git 不要。開発ドキュメント 3.11）
  1. GitHub の公開リリースの最新版を確かめる（ログインなし）。今の版より新しくなければ何もしない
  2. 配布物をダウンロードし、SHA-256 を照らし合わせる
  3. DB の控えと、入れ替える前のファイルの控えを取ってから、本体のファイルを入れ替える
  4. 依存を更新する。失敗したら（Windows で管理画面が開いているときなど）元のファイルに戻す
  5. フォーム用のブラウザ、DB の移行とスキルの配置をやり直す
- **Git で**（開発用や、以前にクローンしたフォルダ）
  最新版があるかを確かめ（git fetch）、独自の変更がなければ早送りで取り込む。失敗したら元に戻す

利用者のデータ（data/・profile/）と作業フォルダの道具（.tools/・.venv/）には触れない。
最後の行に、結果を JSON で出す: {"updated": bool, "from": "...", "to": "...", "message": "..."}
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
#: テストでは、uv の代わりのコマンドを JSON の配列で渡す
UV_ENV = "SALESAI_UV_CMD"
#: 公開リリースを取りに行くリポジトリ（owner/name）
RELEASE_REPO = os.environ.get("SALESAI_RELEASE_REPO", "ybori/sales-ai-core")
#: 入れ替えで触らない場所（利用者のデータと作業フォルダの道具）
PROTECTED = ("data", "profile", ".tools", ".venv", ".claude", ".agents", ".git")
#: 入れたファイルの一覧（次の更新で、なくなったファイルを消すのに使う）
INSTALLED = Path(".tools") / "installed-files.json"


def _uv(root: Path = ROOT) -> list[str]:
    if os.environ.get(UV_ENV):
        return list(json.loads(os.environ[UV_ENV]))
    # このフォルダの uv を先に使う（PC に元からある uv は、版や機種が合わないことがある）
    local = root / ".tools" / "bin" / ("uv.exe" if os.name == "nt" else "uv")
    found = str(local) if local.exists() else shutil.which("uv")
    return [found or str(Path.home() / ".local" / "bin" / "uv")]


def _tool_env(root: Path) -> dict[str, str]:
    """uv の一時保存・Python・フォーム用のブラウザを、作業フォルダに向ける（scripts/env.*）。"""
    tools = root / ".tools"
    env = {
        "UV_CACHE_DIR": str(tools / "uv-cache"),
        "UV_PYTHON_INSTALL_DIR": str(tools / "python"),
        "UV_PYTHON_BIN_DIR": str(tools / "python-bin"),
        "PLAYWRIGHT_BROWSERS_PATH": str(tools / "browsers"),
        # 開発用の道具を入れず、uv が .tools/python に入れた Python だけを使う（scripts/env.*）
        "UV_NO_DEV": "1",
        "UV_MANAGED_PYTHON": "1",
        "UV_PYTHON": "3.12",
    }
    return {k: v for k, v in env.items() if not os.environ.get(k)}


def _run(args: list[str], root: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, **_tool_env(root), "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run(
        args, cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env
    )


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return _run(["git", *args], root)


def update(
    root: Path = ROOT,
    fetch: Callable[[str], dict[str, Any] | None] | None = None,
    download: Callable[[str], bytes] | None = None,
) -> dict[str, object]:
    """フォルダの種類に合わせて更新する（Git の管理下なら Git、そうでなければ公開リリース）。"""
    if (root / ".git").exists():
        return update_git(root)
    return update_from_release(root, fetch or fetch_latest, download or download_bytes)


def update_git(root: Path = ROOT) -> dict[str, object]:
    head = _git(root, "rev-parse", "HEAD").stdout.strip()
    result: dict[str, object] = {"updated": False, "from": head[:7], "to": head[:7]}
    if not head:
        return {
            **result,
            "message": "ZIP などで受け取った版（git の管理下にない）のため、自動では更新しません。"
            "新しい版は担当者から受け取ってください",
        }
    if _git(root, "rev-parse", "--abbrev-ref", "@{u}").returncode != 0:
        return {**result, "message": "取得元のブランチが決まっていないため、自動では更新しません"}
    if _git(root, "fetch", "--quiet").returncode != 0:
        return {
            **result,
            "message": "最新版を確かめられませんでした（GitHub へのログインかネットワークの問題）。"
            "GitHub Desktop で「Fetch origin」→「Pull origin」を押してから、"
            "「はじめる」のメニュー 3 で更新してください",
        }
    behind = int(_git(root, "rev-list", "--count", "HEAD..@{u}").stdout.strip() or 0)
    if behind == 0:
        return {**result, "message": "最新版です"}
    ahead = int(_git(root, "rev-list", "--count", "@{u}..HEAD").stdout.strip() or 0)
    if ahead:
        return {
            **result,
            "message": "このフォルダに独自のコミットがあるため、自動では更新しません"
            "（「はじめる」のメニュー 3 か GitHub Desktop で更新してください）",
        }
    changed = _git(root, "status", "--porcelain", "--untracked-files=no").stdout.strip()
    if changed:
        files = ", ".join(line[3:] for line in changed.splitlines()[:5])
        return {
            **result,
            "message": f"書き換えられたファイルがあるため、自動では更新しません（{files}）",
        }
    uv = _uv()
    if (root / "data" / "salesai.db").is_file():
        backup = _run([*uv, "run", "salesai", "backup"], root)
        if backup.returncode != 0:
            return {**result, "message": "データの控えを取れなかったため、更新を見送りました"}
    if _git(root, "merge", "--ff-only", "--quiet", "@{u}").returncode != 0:
        return {**result, "message": "最新版を取り込めませんでした（早送りできません）"}
    new_head = _git(root, "rev-parse", "HEAD").stdout.strip()
    sync = _run([*uv, "sync", "--frozen", "--no-dev"], root)
    if sync.returncode != 0:
        sync = _run([*uv, "sync", "--no-dev"], root)
    if sync.returncode != 0:
        # コードと依存が食い違ったまま動かさない（管理していないファイルは消さない）
        _git(root, "reset", "--hard", "--quiet", head)
        _run([*uv, "sync", "--frozen", "--no-dev"], root)
        return {
            **result,
            "message": _rolled_back(),
        }
    notes = _after_update(uv, root)
    message = f"最新版に更新しました（{behind} 件の変更）"
    if notes:
        message += "。ただし、" + "。".join(notes)
    return {"updated": True, "from": head[:7], "to": new_head[:7], "message": message}


def _after_update(uv: list[str], root: Path) -> list[str]:
    """フォーム用のブラウザ、DB の移行、スキルの配置をやり直す。失敗しても更新は戻さない。"""
    notes = []
    browser = [*uv, "run", "python", "-m", "playwright", "install", "--only-shell", "chromium"]
    if _run(browser, root).returncode != 0:
        notes.append("問い合わせフォームに送るためのブラウザを新しくできませんでした")
    if _run([*uv, "run", "salesai", "init"], root).returncode != 0:
        notes.append(
            "データの置き場所を新しくできませんでした（続くときは、設定の画面の"
            "「診断ファイルを書き出す」で書き出したファイルを開発者に送ってください）"
        )
    return notes


def _in_app() -> bool:
    """営業AI のアプリから動いているか（「はじめる」のメニューの案内を出さない）。"""
    return os.environ.get("SALESAI_APP") == "1"


def _rolled_back() -> str:
    if _in_app():
        return (
            "新しい版に必要な部品をそろえられなかったため、元の版に戻しました。"
            "営業AI はこのまま使えます。次の晩にもう一度試します"
        )
    return (
        "新しい版に必要な部品をそろえられなかったため、元の版に戻しました。"
        "管理画面を閉じてから、「はじめる」のメニュー 3 で更新してください"
    )


# ---- 公開リリースから -------------------------------------------------------------------


def _https(url: str) -> str:
    """https のアドレスだけを開く（file: などを開かない）。"""
    if not url.startswith("https://"):
        raise ValueError(f"https 以外のアドレスは開きません: {url}")
    return url


def fetch_latest(repo: str = RELEASE_REPO) -> dict[str, Any] | None:
    """公開リリースの最新版（GitHub API）。リリースがまだなければ None。"""
    # https のアドレスだけを開く（_https で確かめている）
    req = urllib.request.Request(  # noqa: S310
        _https(f"https://api.github.com/repos/{repo}/releases/latest"),
        headers={"Accept": "application/vnd.github+json", "User-Agent": "salesai-updater"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310
            data: dict[str, Any] = json.loads(r.read().decode("utf-8"))
            return data
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def download_bytes(url: str) -> bytes:
    # https のアドレスだけを開く（_https で確かめている）
    req = urllib.request.Request(_https(url), headers={"User-Agent": "salesai-updater"})  # noqa: S310
    with urllib.request.urlopen(req, timeout=300) as r:  # noqa: S310
        data: bytes = r.read()
        return data


def _version_tuple(text: str) -> tuple[int, ...]:
    m = re.match(r"v?(\d+(?:\.\d+)*)", text.strip())
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def current_version(root: Path) -> str:
    try:
        text = (root / "pyproject.toml").read_text(encoding="utf-8")
    except OSError:
        return ""
    m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    return m.group(1) if m else ""


def _protected(rel: str) -> bool:
    return rel.split("/", 1)[0] in PROTECTED


def _read_release(data: bytes) -> dict[str, tuple[bytes, bool]]:
    """配布物の ZIP から {相対パス: (中身, 実行権限)} を取り出す。危ないパスがあれば ValueError。"""
    out: dict[str, tuple[bytes, bool]] = {}
    with zipfile.ZipFile(__import__("io").BytesIO(data)) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            name = info.filename.split("/", 1)[1] if "/" in info.filename else ""
            if not name:
                continue
            parts = Path(name).parts
            if name.startswith(("/", "\\")) or ".." in parts or ":" in parts[0]:
                raise ValueError(f"危ない場所の指定があります: {info.filename}")
            out[name] = (z.read(info), bool((info.external_attr >> 16) & 0o111))
    return out


def update_from_release(
    root: Path,
    fetch: Callable[[str], dict[str, Any] | None],
    download: Callable[[str], bytes],
) -> dict[str, object]:
    current = current_version(root)
    result: dict[str, object] = {"updated": False, "from": current, "to": current}
    if not current:
        return {**result, "message": "今の版が分からないため、自動では更新しません"}
    try:
        latest = fetch(RELEASE_REPO)
    except (urllib.error.URLError, OSError, ValueError):
        return {
            **result,
            "message": "最新版を確かめられませんでした（ネットワークの問題）。"
            "あとでもう一度試します",
        }
    if latest is None:
        return {**result, "message": "まだリリースがありません"}
    tag = str(latest.get("tag_name") or "")
    if _version_tuple(tag) <= _version_tuple(current):
        return {**result, "message": "最新版です"}
    version = tag.lstrip("v")
    assets = {a.get("name"): a.get("browser_download_url") for a in latest.get("assets") or []}
    zip_url = assets.get(f"salesai-{version}.zip")
    sha_url = assets.get(f"salesai-{version}.zip.sha256")
    if not zip_url or not sha_url:
        return {
            **result,
            "message": f"新しい版（{tag}）のファイルが見つからないため、更新を見送りました",
        }
    try:
        data = download(str(zip_url))
        expected = download(str(sha_url)).decode("utf-8").split()[0].lower()
    except (urllib.error.URLError, OSError, ValueError):
        return {
            **result,
            "message": "新しい版をダウンロードできなかったため、更新を見送りました。"
            "次の晩にもう一度試します",
        }
    if hashlib.sha256(data).hexdigest() != expected:
        return {
            **result,
            "message": "ダウンロードしたファイルが壊れていた（照合が合わない）ため、"
            "更新を見送りました。次の晩にもう一度試します",
        }
    try:
        files = _read_release(data)
    except (zipfile.BadZipFile, ValueError) as e:
        return {
            **result,
            "message": f"ダウンロードしたファイルを読めなかったため、更新を見送りました（{e}）",
        }
    files = {k: v for k, v in files.items() if not _protected(k)}

    uv = _uv(root)
    has_db = (root / "data" / "salesai.db").is_file()
    if has_db and _run([*uv, "run", "salesai", "backup"], root).returncode != 0:
        return {**result, "message": "データの控えを取れなかったため、更新を見送りました"}

    installed_path = root / INSTALLED
    try:
        old_files = set(json.loads(installed_path.read_text(encoding="utf-8"))["files"])
    except (OSError, ValueError, KeyError):
        old_files = set()
    removed = sorted(p for p in old_files - set(files) if not _protected(p))
    backup = Path(tempfile.mkdtemp(prefix="update-", dir=_ensure(root / ".tools")))
    created: list[str] = []
    try:
        # 入れ替える前のファイルの控え
        for rel in [*files, *removed]:
            src = root / rel
            if src.is_file():
                dest = backup / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
            elif rel in files:
                created.append(rel)
        for rel, (content, executable) in files.items():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            if executable and os.name != "nt":
                target.chmod(0o755)
        for rel in removed:
            (root / rel).unlink(missing_ok=True)

        sync = _run([*uv, "sync", "--frozen", "--no-dev"], root)
        if sync.returncode != 0:
            sync = _run([*uv, "sync", "--no-dev"], root)
        if sync.returncode != 0:
            # コードと依存が食い違ったまま動かさない
            for rel in created:
                (root / rel).unlink(missing_ok=True)
            for src in backup.rglob("*"):
                if src.is_file():
                    dest = root / src.relative_to(backup)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dest)
            _run([*uv, "sync", "--frozen", "--no-dev"], root)
            return {**result, "message": _rolled_back()}
    finally:
        shutil.rmtree(backup, ignore_errors=True)

    installed_path.write_text(
        json.dumps({"version": version, "files": sorted(files)}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    notes = _after_update(uv, root)
    message = f"最新版（{version}）に更新しました"
    if notes:
        message += "。ただし、" + "。".join(notes)
    return {"updated": True, "from": current, "to": version, "message": message}


def _ensure(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def main() -> int:
    out = update()
    # 呼んだ側が読む最後の行は、ASCII だけにする（Windows の文字コードでも化けない）
    with contextlib.suppress(UnicodeEncodeError):
        print(out["message"])
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
