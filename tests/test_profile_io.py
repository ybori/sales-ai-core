"""営業の設定の書き出し・読み込み・控え（#45、FR-25、FR-26）。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from salesai import cli, profile_io, strategy
from salesai.errors import ValidationError
from salesai.paths import Paths
from salesai.web.server import create_app


def test_export_then_import_into_another_folder(
    home: Paths, conn: sqlite3.Connection, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    targeting = home.strategy / "targeting.md"
    targeting.write_text(targeting.read_text("utf-8").replace("150 件", "90 件"), "utf-8")
    strategy.commit(conn, home.profile, home.strategy, "調べる上限を変える")
    capsys.readouterr()
    assert (
        cli.main(["--home", str(home.home), "--json", "profile", "export", "--out", str(tmp_path)])
        == 0
    )
    out = json.loads(capsys.readouterr().out)["data"]
    data = json.loads(Path(out["path"]).read_text("utf-8"))
    assert data["format"] == profile_io.FORMAT and data["strategy_version"] == out["version"]
    assert set(data["files"]) >= {"targeting.md", "messaging.md", "templates/type1.md"} or any(
        k.startswith("templates/") for k in data["files"]
    )
    assert "90 件" in data["files"]["targeting.md"]

    # 別の作業フォルダ（見本のまま）に読み込む
    other_root = tmp_path / "other"
    other_root.mkdir()
    import shutil

    shutil.copytree(home.home / "profile.example", other_root / "profile.example")
    assert cli.main(["--home", str(other_root), "--json", "init"]) == 0
    capsys.readouterr()
    extra = other_root / "profile" / "strategy" / "templates" / "zz.md"
    extra.write_text("# 型: 消える型\n使う相手:\n\n本文\n", "utf-8")
    assert cli.main(["--home", str(other_root), "strategy", "commit", "--note", "型を足す"]) == 0
    capsys.readouterr()
    assert cli.main(["--home", str(other_root), "--json", "profile", "import", out["path"]]) == 0
    got = json.loads(capsys.readouterr().out)["data"]
    assert got["version"] and got["version"] >= 2
    assert "90 件" in (other_root / "profile" / "strategy" / "targeting.md").read_text("utf-8")
    assert not extra.exists()  # 読み込んだ型だけになる
    # 控え（版の写し）が作業フォルダの中に残る（FR-26）
    assert (other_root / "profile" / "versions" / f"v{got['version']}" / "targeting.md").is_file()
    # 同じものをもう一度読み込んでも版は増えない
    assert cli.main(["--home", str(other_root), "--json", "profile", "import", out["path"]]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["version"] is None


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        (b"not json", "profile_invalid"),
        (json.dumps({"format": "other"}).encode(), "profile_invalid"),
        (
            json.dumps({"format": profile_io.FORMAT, "format_version": 99, "files": {}}).encode(),
            "profile_version",
        ),
        (
            json.dumps(
                {"format": profile_io.FORMAT, "format_version": 1, "files": {"../evil.md": "x"}}
            ).encode(),
            "profile_invalid",
        ),
        (
            json.dumps(
                {"format": profile_io.FORMAT, "format_version": 1, "files": {"targeting.md": "x"}}
            ).encode(),
            "profile_invalid",
        ),
        (b"x" * (profile_io.MAX_BYTES + 1), "profile_too_large"),
    ],
)
def test_rejects_wrong_files(payload: bytes, code: str) -> None:
    with pytest.raises(ValidationError) as e:
        profile_io.parse(payload)
    assert e.value.code == code


def test_invalid_contents_restore_previous(home: Paths, conn: sqlite3.Connection) -> None:
    before = {p.name: p.read_text("utf-8") for p in home.strategy.glob("*.md")}
    files = profile_io.export(home.strategy, 1)["files"]
    files["scoring.md"] = files["scoring.md"].replace(": 25", ": 99")  # 合計が 100 にならない
    data = json.dumps({"format": profile_io.FORMAT, "format_version": 1, "files": files}).encode()
    with pytest.raises(ValidationError):
        profile_io.import_files(conn, home.profile, home.strategy, data)
    assert {p.name: p.read_text("utf-8") for p in home.strategy.glob("*.md")} == before


def test_web_export_and_import(home: Paths, conn: sqlite3.Connection) -> None:
    client = TestClient(create_app(home, token="t"))
    page = client.get("/strategy").text
    assert "書き出す" in page and "読み込む" in page
    r = client.get("/strategy/export")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    data = json.loads(r.content)
    data["files"]["targeting.md"] = data["files"]["targeting.md"].replace("150 件", "70 件")
    body = json.dumps(data, ensure_ascii=False).encode()
    r = client.post(
        "/strategy/import",
        files={"file": ("設定.json", body, "application/json")},
        headers={"X-CSRF-Token": "t"},
    )
    assert "にしました" in r.text
    assert strategy.load_daily_target(home.strategy).max_candidates == 70
    r = client.post(
        "/strategy/import",
        files={"file": ("x.json", b"{}", "application/json")},
        headers={"X-CSRF-Token": "t"},
    )
    assert "flash ng" in r.text
