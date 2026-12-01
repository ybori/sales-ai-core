"""Codex のコマンド版を、作業フォルダの .tools/codex に入れる（npm や Homebrew がなくてよい）。

- OpenAI が GitHub の公開リリース（openai/codex）で配っている、公式のパッケージ
  （`codex-package-<機種>.tar.gz`）を使う。ログインなし
- 取得したファイルは、GitHub が示す SHA-256 と、リリースに付いている `codex-package_SHA256SUMS`
  の両方と照らし合わせる。どちらかが合わなければ入れない
- 作業フォルダの外に書かない。PATH やシェルの設定も変えない（NFR-11）。
  営業AI は、入れた場所のコマンドを直接呼ぶ（aitools.find）
- ログインは Codex 自身が行う（営業AI はパスワードもトークンも扱わない）

通信先は GitHub（api.github.com と、リリースのファイルの置き場）だけ（NFR-02）。
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from collections.abc import Callable
from contextlib import closing, suppress
from pathlib import Path
from typing import IO, Any

from salesai.errors import SalesAIError

RELEASE_API = "https://api.github.com/repos/openai/codex/releases/latest"
ALLOWED_PREFIXES = (
    "https://api.github.com/repos/openai/codex/",
    "https://github.com/openai/codex/releases/download/",
)
SUMS_ASSET = "codex-package_SHA256SUMS"
TIMEOUT_SECONDS = 60
#: パッケージの大きさの上限（2026年11月で 180〜220MB）
MAX_BYTES = 800_000_000
USER_AGENT = "salesai-codex-install/0.1"
DIR_NAME = "codex"
CURRENT_FILE = "current"

Opener = Callable[[str], IO[bytes]]


def target(system: str | None = None, machine: str | None = None) -> str | None:
    """この PC に合うパッケージの名前の一部。合うものがなければ None。"""
    system = (system or platform.system()).lower()
    machine = (machine or platform.machine()).lower()
    arch = {"arm64": "aarch64", "aarch64": "aarch64", "x86_64": "x86_64", "amd64": "x86_64"}.get(
        machine
    )
    if arch is None:
        return None
    if system == "darwin":
        return f"{arch}-apple-darwin"
    if system == "windows":
        return f"{arch}-pc-windows-msvc"
    if system == "linux":
        return f"{arch}-unknown-linux-musl"
    return None


def root(workspace: Path) -> Path:
    from salesai import workspace as ws

    return ws.tools_dir(workspace) / DIR_NAME


def installed_command(workspace: Path) -> Path | None:
    """作業フォルダに入れた Codex のコマンド。なければ None。"""
    base = root(workspace)
    try:
        version = (base / CURRENT_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not version or "/" in version or "\\" in version or version.startswith("."):
        return None
    exe = "codex.exe" if os.name == "nt" else "codex"
    path = base / version / "bin" / exe
    return path if path.is_file() else None


def _default_opener(url: str) -> IO[bytes]:
    if not url.startswith(ALLOWED_PREFIXES):
        raise ValueError("Codex の公式リリース以外には接続しません")
    accept = "application/vnd.github+json" if url.startswith(ALLOWED_PREFIXES[0]) else "*/*"
    req = urllib.request.Request(  # noqa: S310
        url, headers={"User-Agent": USER_AGENT, "Accept": accept}
    )
    resp: IO[bytes] = urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS)  # noqa: S310
    return resp


def _unreachable(e: Exception) -> SalesAIError:
    return SalesAIError(
        "codex_unreachable",
        "Codex の公式リリースを取得できませんでした",
        hint="インターネットにつながっているか確かめて、時間をおいてもう一度試してください",
    )


def _latest(get: Opener) -> dict[str, Any]:
    try:
        with closing(get(RELEASE_API)) as resp:
            data: dict[str, Any] = json.loads(resp.read(5_000_000).decode("utf-8"))
    except (OSError, ValueError) as e:
        raise _unreachable(e) from e
    return data


def _asset(release: dict[str, Any], name: str) -> dict[str, Any]:
    for a in release.get("assets") or []:
        if a.get("name") == name:
            url = str(a.get("browser_download_url") or "")
            if not url.startswith(ALLOWED_PREFIXES[1]):
                break
            return dict(a)
    raise SalesAIError(
        "codex_asset_missing",
        f"Codex の公式リリースに {name} が見つかりませんでした",
        hint="公式の案内を開いて入れてください",
    )


def _digest_of(asset: dict[str, Any]) -> str:
    digest = str(asset.get("digest") or "")
    if not digest.startswith("sha256:") or len(digest) != 7 + 64:
        raise SalesAIError(
            "codex_no_digest",
            "Codex のファイルの確かめ方（SHA-256）が公開されていないため、入れませんでした",
            hint="公式の案内を開いて入れてください",
        )
    return digest[7:].lower()


def _sums(get: Opener, url: str) -> dict[str, str]:
    try:
        with closing(get(url)) as resp:
            text = resp.read(1_000_000).decode("utf-8")
    except (OSError, ValueError) as e:
        raise _unreachable(e) from e
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and len(parts[0]) == 64:
            out[parts[1].lstrip("*")] = parts[0].lower()
    return out


def _extract(archive: Path, dest: Path) -> None:
    with tarfile.open(archive, "r:gz") as tar:
        if hasattr(tarfile, "data_filter"):
            tar.extractall(dest, filter="data")
            return
        base = dest.resolve()
        for m in tar.getmembers():  # Python 3.11 の古い版：外に書くものを拒む
            path = (dest / m.name).resolve()
            if (
                not path.is_relative_to(base)
                or m.issym()
                or m.islnk()
                or m.isdev()
                or Path(m.name).is_absolute()
            ):
                raise SalesAIError(
                    "codex_bad_archive", "Codex のファイルの中身が想定と違うため、入れませんでした"
                )
        tar.extractall(dest)  # noqa: S202


def install(
    workspace: Path,
    opener: Opener | None = None,
    progress: Callable[[str], None] | None = None,
    check_version: bool = True,
) -> dict[str, str]:
    """最新の Codex を作業フォルダに入れる。入れた版と、コマンドの場所を返す。"""
    name = target()
    if name is None:
        raise SalesAIError(
            "codex_unsupported",
            "この PC の種類に合う Codex のパッケージがありません",
            hint="公式の案内を開いて入れてください",
        )
    get = opener or _default_opener
    say = progress or (lambda _m: None)
    release = _latest(get)
    tag = str(release.get("tag_name") or "")
    if not tag or "/" in tag or "\\" in tag or tag.startswith("."):
        raise SalesAIError("codex_asset_missing", "Codex の公式リリースの版を読めませんでした")
    package = f"codex-package-{name}.tar.gz"
    asset = _asset(release, package)
    expected = _digest_of(asset)
    sums = _sums(get, str(_asset(release, SUMS_ASSET)["browser_download_url"]))
    if sums.get(package) != expected:
        raise SalesAIError(
            "codex_digest_mismatch",
            "Codex のファイルの確かめ方が食い違っているため、入れませんでした",
            hint="時間をおいてもう一度試すか、公式の案内を開いて入れてください",
        )
    base = root(workspace)
    base.mkdir(parents=True, exist_ok=True)
    tmp = base / f"{package}.download"
    size_mb = int(asset.get("size") or 0) // 1_000_000
    say(f"Codex {tag} を取得しています（約 {size_mb}MB）")
    sha = hashlib.sha256()
    try:
        with closing(get(str(asset["browser_download_url"]))) as resp, tmp.open("wb") as f:
            size = 0
            while chunk := resp.read(1 << 20):
                size += len(chunk)
                if size > MAX_BYTES:
                    raise SalesAIError("codex_too_large", "ファイルが大きすぎるため止めました")
                sha.update(chunk)
                f.write(chunk)
    except (OSError, ValueError) as e:
        tmp.unlink(missing_ok=True)
        raise _unreachable(e) from e
    except SalesAIError:
        tmp.unlink(missing_ok=True)
        raise
    if sha.hexdigest() != expected:
        tmp.unlink(missing_ok=True)
        raise SalesAIError(
            "codex_digest_mismatch",
            "取得した Codex のファイルが公開されているものと一致しないため、入れませんでした",
            hint="時間をおいてもう一度試してください",
        )
    say("取り出しています")
    staging = base / f"{tag}.partial"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir()
    try:
        _extract(tmp, staging)
    except (tarfile.TarError, OSError) as e:
        shutil.rmtree(staging, ignore_errors=True)
        raise SalesAIError(
            "codex_bad_archive",
            "Codex のファイルを取り出せませんでした",
            hint="もう一度試してください",
        ) from e
    finally:
        tmp.unlink(missing_ok=True)
    exe = staging / "bin" / ("codex.exe" if os.name == "nt" else "codex")
    if not exe.is_file():
        shutil.rmtree(staging, ignore_errors=True)
        raise SalesAIError(
            "codex_bad_archive",
            "Codex のファイルの中に、コマンドが見つかりませんでした",
            hint="公式の案内を開いて入れてください",
        )
    final = base / tag
    shutil.rmtree(final, ignore_errors=True)
    staging.rename(final)
    exe = final / exe.relative_to(staging)
    version = tag
    if check_version:
        res = subprocess.run(  # noqa: S603
            [str(exe), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            stdin=subprocess.DEVNULL,
            check=False,
        )
        if res.returncode != 0:
            raise SalesAIError(
                "codex_not_runnable",
                "入れた Codex を動かせませんでした",
                hint="公式の案内を開いて入れてください",
            )
        version = (res.stdout.strip().splitlines() or [tag])[0]
    (base / CURRENT_FILE).write_text(tag + "\n", encoding="utf-8")
    # 前に入れた版を片付ける（今の版だけを残す）
    for old in base.iterdir():
        if old.is_dir() and old.name != tag:
            with suppress(OSError):
                shutil.rmtree(old)
    say(f"Codex を入れました（{version}）")
    return {"tag": tag, "version": version, "path": str(exe)}


def main() -> int:  # pragma: no cover - 管理画面のボタンから別の処理として動かす
    from salesai.paths import get_paths

    try:
        out = install(get_paths(None).home, progress=lambda m: print(m, flush=True))
    except SalesAIError as e:
        print(f"エラー: {e.message}", flush=True)
        if e.hint:
            print(f"対処: {e.hint}", flush=True)
        return 1
    print(f"入れた場所: {out['path']}", flush=True)
    print("次に「ブラウザでログイン」を押してください。", flush=True)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
