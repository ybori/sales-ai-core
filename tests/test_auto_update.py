"""自動更新（scripts/auto_update.py）。手元の git リポジトリと、uv の代わりで確かめる。"""

from __future__ import annotations

import importlib.util
import json
import os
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
    assert "今の版が分からない" in str(au.update(plain)["message"])  # Git なし → リリースの経路


def test_main_prints_json(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(au, "update", lambda: {"updated": False, "message": "最新版です"})
    assert au.main() == 0
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert json.loads(last)["message"] == "最新版です"


# ---- 公開リリースから（Git なし） ----------------------------------------------------------


def _release_zip(version: str, files: dict[str, str], executable: tuple[str, ...] = ()) -> bytes:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            info = zipfile.ZipInfo(f"salesai-{version}/{name}")
            info.external_attr = (0o100755 if name in executable else 0o100644) << 16
            z.writestr(info, text)
    return buf.getvalue()


class FakeGitHub:
    """公開リリースの代わり（ネットワークに出ない）。"""

    def __init__(
        self, version: str, files: dict[str, str], executable: tuple[str, ...] = ()
    ) -> None:
        import hashlib

        self.version = version
        self.zip = _release_zip(version, files, executable)
        self.sha = hashlib.sha256(self.zip).hexdigest()
        self.fail_download = False

    def fetch(self, repo: str) -> dict[str, object] | None:
        base = f"https://github.com/{repo}/releases/download/v{self.version}"
        return {
            "tag_name": f"v{self.version}",
            "assets": [
                {"name": f"salesai-{self.version}.zip", "browser_download_url": f"{base}/a.zip"},
                {
                    "name": f"salesai-{self.version}.zip.sha256",
                    "browser_download_url": f"{base}/a.sha",
                },
            ],
        }

    def download(self, url: str) -> bytes:
        if self.fail_download:
            raise OSError("network down")
        return self.zip if url.endswith(".zip") else f"{self.sha}  x.zip\n".encode()


@pytest.fixture
def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """ZIP で入れた作業フォルダ（Git なし）。版 0.1.0。"""
    root = tmp_path / "work"
    (root / "src").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\nversion = "0.1.0"\n', "utf-8")
    (root / "src" / "app.py").write_text("v1", "utf-8")
    (root / "old_only.txt").write_text("消える予定", "utf-8")
    (root / "data").mkdir()
    (root / "data" / "salesai.db").write_bytes(b"db")
    (root / "profile").mkdir()
    (root / "profile" / "mine.md").write_text("利用者の営業ロジック", "utf-8")
    (root / ".tools").mkdir()
    (root / ".tools" / "installed-files.json").write_text(
        json.dumps({"version": "0.1.0", "files": ["pyproject.toml", "src/app.py", "old_only.txt"]}),
        "utf-8",
    )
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
    return root, log


NEW = {
    "pyproject.toml": '[project]\nversion = "0.2.0"\n',
    "src/app.py": "v2",
    "src/new.py": "新しいファイル",
    "salesai": "#!/bin/sh\n",
    "data/.gitkeep": "",
    "profile/evil.md": "上書きしてはいけない",
}


def test_release_update_replaces_program_and_keeps_user_data(installed: tuple[Path, Path]) -> None:
    root, log = installed
    gh = FakeGitHub("0.2.0", NEW, executable=("salesai",))
    out = au.update(root, fetch=gh.fetch, download=gh.download)
    assert out["updated"] is True and out["from"] == "0.1.0" and out["to"] == "0.2.0"
    assert (root / "src" / "app.py").read_text("utf-8") == "v2"
    assert (root / "src" / "new.py").exists() and not (root / "old_only.txt").exists()
    assert (root / "profile" / "mine.md").read_text("utf-8") == "利用者の営業ロジック"
    assert not (root / "profile" / "evil.md").exists()  # 利用者の場所には書かない
    assert (root / "data" / "salesai.db").read_bytes() == b"db"
    if os.name != "nt":
        assert os.access(root / "salesai", os.X_OK)
    listed = json.loads((root / ".tools" / "installed-files.json").read_text("utf-8"))
    assert listed["version"] == "0.2.0" and "src/new.py" in listed["files"]
    calls = log.read_text("utf-8").splitlines()
    assert calls[0] == "run salesai backup" and calls[1].startswith("sync")
    assert any("--only-shell" in c for c in calls) and "run salesai init" in calls
    # 2回目は「最新版です」
    assert au.update(root, fetch=gh.fetch, download=gh.download)["message"] == "最新版です"


def test_t22_release_update_rolls_back_when_sync_fails(
    installed: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """T-22：更新に失敗したら元の版に戻り、データと営業ロジックが残る（公開リリースからの更新）。"""
    root, _ = installed
    monkeypatch.setenv("FAKE_UV_FAIL", "sync")
    gh = FakeGitHub("0.2.0", NEW)
    monkeypatch.delenv("SALESAI_APP", raising=False)
    out = au.update(root, fetch=gh.fetch, download=gh.download)
    assert out["updated"] is False and "元の版に戻しました" in str(out["message"])
    assert "「はじめる」" in str(out["message"])
    assert (root / "src" / "app.py").read_text("utf-8") == "v1"
    # アプリから動いているときは、アプリの利用者に関係のない「はじめる」の案内を出さない
    monkeypatch.setenv("SALESAI_APP", "1")
    out = au.update(root, fetch=gh.fetch, download=gh.download)
    assert "元の版に戻しました" in str(out["message"]) and "はじめる" not in str(out["message"])
    assert (root / "old_only.txt").exists() and not (root / "src" / "new.py").exists()
    assert 'version = "0.1.0"' in (root / "pyproject.toml").read_text("utf-8")
    assert not list((root / ".tools").glob("update-*"))  # 控えは片付ける


def test_release_update_refuses_bad_downloads(installed: tuple[Path, Path]) -> None:
    root, _ = installed
    gh = FakeGitHub("0.2.0", NEW)
    gh.sha = "0" * 64
    assert "壊れていた" in str(au.update(root, fetch=gh.fetch, download=gh.download)["message"])
    gh2 = FakeGitHub("0.2.0", {"../evil.txt": "x"})
    assert "危ない場所" in str(au.update(root, fetch=gh2.fetch, download=gh2.download)["message"])
    gh3 = FakeGitHub("0.2.0", NEW)
    gh3.fail_download = True
    assert "ダウンロードできなかった" in str(
        au.update(root, fetch=gh3.fetch, download=gh3.download)["message"]
    )
    assert (root / "src" / "app.py").read_text("utf-8") == "v1"  # どれも何も変えない


def test_release_update_other_cases(installed: tuple[Path, Path]) -> None:
    root, _ = installed
    assert au.update(root, fetch=lambda r: None)["message"] == "まだリリースがありません"
    old = FakeGitHub("0.1.0", NEW)
    assert au.update(root, fetch=old.fetch, download=old.download)["message"] == "最新版です"

    def offline(repo: str) -> dict[str, object] | None:
        raise OSError("offline")

    assert "ネットワーク" in str(au.update(root, fetch=offline)["message"])
    no_assets = lambda repo: {"tag_name": "v0.3.0", "assets": []}  # noqa: E731
    assert "ファイルが見つからない" in str(au.update(root, fetch=no_assets)["message"])
    assert au._version_tuple("v1.10.0") > au._version_tuple("1.9.9")


def test_https_only() -> None:
    with pytest.raises(ValueError):
        au._https("file:///etc/passwd")
    assert au._https("https://api.github.com/x") == "https://api.github.com/x"
