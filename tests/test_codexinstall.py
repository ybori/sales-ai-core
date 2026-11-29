"""Codex を作業フォルダに入れる（npm や Homebrew がなくてよい）。通信は差し替える。"""

from __future__ import annotations

import hashlib
import io
import json
import os
import tarfile
from pathlib import Path

import pytest

from salesai import aitools, codexinstall
from salesai.errors import SalesAIError

BASE = "https://github.com/openai/codex/releases/download/rust-v9.9.9/"


def _package(extra: dict[str, bytes] | None = None) -> bytes:
    exe = "bin/codex.exe" if os.name == "nt" else "bin/codex"
    files = {
        exe: b"#!/bin/sh\necho codex-cli 9.9.9\n",
        "codex-path/rg": b"rg",
        "codex-package.json": b"{}",
        **(extra or {}),
    }
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _site(package: bytes, digest: str | None = None, sums: str | None = None) -> dict[str, bytes]:
    name = f"codex-package-{codexinstall.target()}.tar.gz"
    real = hashlib.sha256(package).hexdigest()
    release = {
        "tag_name": "rust-v9.9.9",
        "assets": [
            {
                "name": name,
                "size": len(package),
                "digest": "sha256:" + (digest or real),
                "browser_download_url": BASE + name,
            },
            {
                "name": codexinstall.SUMS_ASSET,
                "digest": "sha256:" + "0" * 64,
                "browser_download_url": BASE + codexinstall.SUMS_ASSET,
            },
        ],
    }
    return {
        codexinstall.RELEASE_API: json.dumps(release).encode(),
        BASE + name: package,
        BASE + codexinstall.SUMS_ASSET: (sums or f"{digest or real}  {name}\n").encode(),
    }


def _opener(site: dict[str, bytes], seen: list[str]) -> codexinstall.Opener:
    def get(url: str) -> io.BytesIO:
        seen.append(url)
        return io.BytesIO(site[url])

    return get


def test_installs_into_the_workspace_and_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if codexinstall.target() is None:
        pytest.skip("この機種のパッケージはない")
    seen: list[str] = []
    messages: list[str] = []
    out = codexinstall.install(
        tmp_path,
        opener=_opener(_site(_package()), seen),
        progress=messages.append,
        check_version=False,
    )
    assert out["tag"] == "rust-v9.9.9"
    exe = Path(out["path"])
    assert exe.is_file() and exe.is_relative_to(tmp_path / ".tools" / "codex")
    assert all(u.startswith(codexinstall.ALLOWED_PREFIXES) for u in seen)
    assert not list((tmp_path / ".tools" / "codex").glob("*.download"))
    assert codexinstall.installed_command(tmp_path) == exe
    # PATH になくても、作業フォルダに入れたものを使う。検索用の rg も PATH の前に足す
    monkeypatch.delenv(aitools.CMD_ENV.format("CODEX"), raising=False)
    monkeypatch.setattr(aitools.shutil, "which", lambda name: None)
    cmd = aitools.find("codex", home=tmp_path / "nohome", workspace=tmp_path)
    assert cmd == [str(exe)]
    path = aitools.tool_env(cmd)["PATH"].split(os.pathsep)
    assert path[0].endswith("codex-path") and path[1] == str(exe.parent)
    # 入れ直すと、前の版は片付けられる
    (tmp_path / ".tools" / "codex" / "rust-v1.0.0").mkdir()
    codexinstall.install(tmp_path, opener=_opener(_site(_package()), []), check_version=False)
    assert sorted(p.name for p in (tmp_path / ".tools" / "codex").iterdir()) == [
        "current",
        "rust-v9.9.9",
    ]


def test_refuses_when_the_file_does_not_match(tmp_path: Path) -> None:
    if codexinstall.target() is None:
        pytest.skip("この機種のパッケージはない")
    package = _package()
    # GitHub の SHA-256 と、取得したファイルが違う
    with pytest.raises(SalesAIError) as e:
        codexinstall.install(
            tmp_path, opener=_opener(_site(package, digest="a" * 64), []), check_version=False
        )
    assert e.value.code == "codex_digest_mismatch"
    # 2つの確かめ方（GitHub と SHA256SUMS）が食い違う
    name = f"codex-package-{codexinstall.target()}.tar.gz"
    with pytest.raises(SalesAIError) as e:
        codexinstall.install(
            tmp_path,
            opener=_opener(_site(package, sums=f"{'b' * 64}  {name}\n"), []),
            check_version=False,
        )
    assert e.value.code == "codex_digest_mismatch"
    assert codexinstall.installed_command(tmp_path) is None


def test_refuses_archives_that_write_outside(tmp_path: Path) -> None:
    if codexinstall.target() is None:
        pytest.skip("この機種のパッケージはない")
    bad = _package({"../../escape.txt": b"x"})
    with pytest.raises(SalesAIError) as e:
        codexinstall.install(tmp_path, opener=_opener(_site(bad), []), check_version=False)
    assert e.value.code == "codex_bad_archive"
    assert not (tmp_path.parent / "escape.txt").exists()
    assert codexinstall.installed_command(tmp_path) is None


def test_targets_and_guards(tmp_path: Path) -> None:
    assert codexinstall.target("Darwin", "arm64") == "aarch64-apple-darwin"
    assert codexinstall.target("Windows", "AMD64") == "x86_64-pc-windows-msvc"
    assert codexinstall.target("Linux", "x86_64") == "x86_64-unknown-linux-musl"
    assert codexinstall.target("Windows", "i686") is None
    with pytest.raises(ValueError):
        codexinstall._default_opener("https://example.com/codex.tar.gz")
    # current に変な値が書かれていても、作業フォルダの外を指さない
    base = tmp_path / ".tools" / "codex"
    base.mkdir(parents=True)
    (base / "current").write_text("../../bin\n", "utf-8")
    assert codexinstall.installed_command(tmp_path) is None
