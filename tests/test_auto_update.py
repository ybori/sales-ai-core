"""自動更新（scripts/auto_update.py）。手元の git リポジトリと、uv の代わりで確かめる。"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "auto_update", ROOT / "scripts" / "auto_update.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


au = _load()


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


def commit(repo: Path, name: str, text: str) -> None:
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", name)


@pytest.fixture
def repos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    """配布元（origin）と、配布元を更新する人のクローン（work）と、クライアントの PC（client）。"""
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    work = tmp_path / "work"
    git(tmp_path, "clone", "-q", str(origin), str(work))
    for repo in (work,):
        git(repo, "config", "user.email", "t@example.com")
        git(repo, "config", "user.name", "t")
        git(repo, "config", "commit.gpgsign", "false")
    git(work, "checkout", "-q", "-b", "main")
    (work / ".gitignore").write_text("data/\nprofile/\n", encoding="utf-8")
    commit(work, "app.txt", "v1")
    git(work, "push", "-q", "-u", "origin", "main")
    client = tmp_path / "client"
    git(tmp_path, "clone", "-q", str(origin), str(client))
    for k, v in (("user.email", "c@example.com"), ("user.name", "c"), ("commit.gpgsign", "false")):
        git(client, "config", k, v)
    # uv の代わり：呼ばれた引数を記録し、FAKE_UV_FAIL に含まれる操作なら失敗する
    fake = tmp_path / "fake_uv.py"
    log = tmp_path / "uv.log"
    fake.write_text(
        "import os, sys\n"
        f"open({str(log)!r}, 'a', encoding='utf-8').write(' '.join(sys.argv[1:]) + '\\n')\n"
        "fail = os.environ.get('FAKE_UV_FAIL', '')\n"
        "sys.exit(1 if fail and fail in ' '.join(sys.argv[1:]) else 0)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(au.UV_ENV, json.dumps([sys.executable, str(fake)]))
    monkeypatch.delenv("FAKE_UV_FAIL", raising=False)
    return work, client, log


def test_up_to_date_does_nothing(repos: tuple[Path, Path, Path]) -> None:
    _, client, log = repos
    out = au.update(client)
    assert out["updated"] is False and out["message"] == "最新版です"
    assert not log.exists()


def test_new_version_is_pulled_with_backup(repos: tuple[Path, Path, Path]) -> None:
    work, client, log = repos
    (client / "data").mkdir()
    (client / "data" / "salesai.db").write_bytes(b"db")
    (client / "profile").mkdir()
    (client / "profile" / "mine.md").write_text("利用者の営業ロジック", encoding="utf-8")
    commit(work, "app.txt", "v2")
    git(work, "push", "-q")
    out = au.update(client)
    assert out["updated"] is True and "1 件の変更" in str(out["message"])
    assert (client / "app.txt").read_text(encoding="utf-8") == "v2"
    calls = log.read_text(encoding="utf-8").splitlines()
    assert calls[0] == "run salesai backup" and calls[1].startswith("sync")
    assert "run salesai init" in calls
    assert (client / "profile" / "mine.md").exists()  # 利用者のデータは触らない


def test_local_changes_block_auto_update(repos: tuple[Path, Path, Path]) -> None:
    work, client, _ = repos
    commit(work, "app.txt", "v2")
    git(work, "push", "-q")
    (client / "app.txt").write_text("手で直した", encoding="utf-8")
    out = au.update(client)
    assert out["updated"] is False and "書き換えられたファイル" in str(out["message"])
    git(client, "checkout", "-q", "--", "app.txt")
    commit(client, "mine.txt", "独自")
    out = au.update(client)
    assert out["updated"] is False and "独自のコミット" in str(out["message"])


def test_failed_sync_rolls_back(
    repos: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    work, client, _ = repos
    before = git(client, "rev-parse", "HEAD")
    commit(work, "app.txt", "v2")
    git(work, "push", "-q")
    monkeypatch.setenv("FAKE_UV_FAIL", "sync")
    out = au.update(client)
    assert out["updated"] is False and "元の版に戻しました" in str(out["message"])
    assert git(client, "rev-parse", "HEAD") == before
    assert (client / "app.txt").read_text(encoding="utf-8") == "v1"


def test_other_failures(
    repos: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    work, client, _ = repos
    commit(work, "app.txt", "v2")
    git(work, "push", "-q")
    (client / "data").mkdir()
    (client / "data" / "salesai.db").write_bytes(b"db")
    monkeypatch.setenv("FAKE_UV_FAIL", "backup")
    assert "控えを取れなかった" in str(au.update(client)["message"])
    monkeypatch.setenv("FAKE_UV_FAIL", "playwright")
    out = au.update(client)
    assert out["updated"] is True and "ブラウザ" in str(out["message"])
    # 取得元に届かない
    git(client, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
    assert "確かめられませんでした" in str(au.update(client)["message"])
    # 追跡するブランチがない・git の管理下にない
    git(client, "checkout", "-q", "-b", "local-only")
    assert "取得元のブランチ" in str(au.update(client)["message"])
    plain = tmp_path / "plain"
    plain.mkdir()
    assert "git の管理下にない" in str(au.update(plain)["message"])


def test_main_prints_json(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(au, "update", lambda: {"updated": False, "message": "最新版です"})
    assert au.main() == 0
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert json.loads(last)["message"] == "最新版です"
