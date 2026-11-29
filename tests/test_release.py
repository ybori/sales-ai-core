"""リリースの配布物（scripts/build_release.py、開発ドキュメント 3.11、T-28）。"""

from __future__ import annotations

import importlib.util
import json
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "build_release", ROOT / "scripts" / "build_release.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


br = _load()


def test_archive_has_what_users_need_and_nothing_else(tmp_path: Path) -> None:
    info = br.build(tmp_path)
    version = br.project_version()
    assert info["version"] == version and info["files"] > 50
    archive = tmp_path / f"salesai-{version}.zip"
    with zipfile.ZipFile(archive) as z:
        names = {n.split("/", 1)[1] for n in z.namelist()}
        modes = {
            n.split("/", 1)[1]: (i.external_attr >> 16) & 0o777
            for n, i in ((n, z.getinfo(n)) for n in z.namelist())
        }
    for needed in (
        "pyproject.toml",
        "uv.lock",
        "src/salesai/cli.py",
        "skills/routine/SKILL.md",
        "scripts/install.sh",
        "scripts/auto_update.py",
        "profile.example/strategy/targeting.md",
        "AGENTS.md",
        "data/.gitkeep",
    ):
        assert needed in names, needed
    assert not any(n.startswith(("tests/", ".github/", "profiles/", "private/")) for n in names)
    assert "scripts/build_release.py" not in names
    assert modes["はじめる-Mac.command"] == 0o755 and modes["pyproject.toml"] == 0o644
    sha = (tmp_path / f"salesai-{version}.zip.sha256").read_text("utf-8").split()[0]
    assert sha == info["sha256"] and len(sha) == 64
    assert json.loads((tmp_path / "release.json").read_text("utf-8"))["archive"] == archive.name


def test_tag_must_match_version(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as e:
        br.build(tmp_path, tag="v999.0.0")
    assert "合いません" in str(e.value)
    v = br.project_version()
    assert br.build(tmp_path, tag=f"v{v}")["version"] == v


def test_t28_user_data_and_secrets_are_refused() -> None:
    assert br.problems(
        [
            "profile/strategy/targeting.md",
            "profiles/client/strategy/targeting.md",
            "data/salesai.db",
            "data/exports/x.csv",
            "src/.env",
            "keys/server.pem",
            "config/credentials.json",
            "profiles/x/private-terms.txt",
        ]
    ) == [
        "profile/strategy/targeting.md",
        "profiles/client/strategy/targeting.md",
        "data/salesai.db",
        "data/exports/x.csv",
        "src/.env",
        "keys/server.pem",
        "config/credentials.json",
        "profiles/x/private-terms.txt",
    ]
    assert (
        br.problems(
            ["data/.gitkeep", "profile.example/strategy/targeting.md", "src/salesai/cli.py"]
        )
        == []
    )


def test_versions_agree() -> None:
    from salesai import __version__

    assert __version__ == br.project_version()


def test_main_prints_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert br.main(["--out", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)["version"] == br.project_version()


def test_app_version_matches_body_version() -> None:
    """アプリの版は本体（pyproject.toml）と同じにする（リリースのタグで両方を作るため）。"""
    import json
    import tomllib

    root = Path(__file__).resolve().parents[1]
    body = tomllib.loads((root / "pyproject.toml").read_text("utf-8"))["project"]["version"]
    conf = json.loads((root / "app" / "src-tauri" / "tauri.conf.json").read_text("utf-8"))
    cargo = tomllib.loads((root / "app" / "src-tauri" / "Cargo.toml").read_text("utf-8"))
    assert conf["version"] == body
    assert cargo["package"]["version"] == body
