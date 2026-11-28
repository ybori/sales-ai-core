"""デモ用のデータ。架空の事業者だけで、試験モードがオンで、全画面とシートに中身が入る。"""

from __future__ import annotations

import json
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from salesai import cli, db, demo, settings, sheets
from salesai.errors import StateError
from salesai.paths import Paths, get_paths
from salesai.web import server


@pytest.fixture
def demo_paths(home: Paths) -> Paths:
    return get_paths(home.home, "data/demo.db")


def test_refuses_the_real_db(home: Paths, capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(["demo", "seed", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 4 and out["error"]["code"] == "not_demo_db"
    assert not home.db.exists()


def test_seed_fills_every_screen(demo_paths: Paths, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--db", "data/demo.db", "demo", "seed", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)["data"]
    assert out["leads"] >= 15 and out["sends"] == 5 and out["replies"] == 4
    assert demo_paths.db.name == "demo.db" and demo_paths.db.exists()
    conn = db.open_db(demo_paths.db)
    assert settings.get(conn, "test_mode") == "1"
    assert conn.execute("SELECT COUNT(*) FROM sends WHERE dry_run = 0").fetchone()[0] == 0
    # 架空の事業者だけ（例示用ドメイン）
    for row in conn.execute("SELECT url, email FROM leads"):
        assert re.search(r"\.example\.jp|instagram\.com/sample_", row["url"]), row["url"]
        assert row["email"] is None or row["email"].endswith(".example.jp")
    with pytest.raises(StateError):
        demo.seed(conn, demo_paths)  # 2回目は入れない

    client = TestClient(server.create_app(demo_paths, token="t"), base_url="http://127.0.0.1")
    for path, word in [
        ("/queue", "承認待ち"),
        ("/queue?status=redo_requested", "もっと短く"),
        ("/leads", "サンプルトレーナーズ"),
        ("/report", "成約"),
        ("/history", "v1"),
        ("/settings", "デモ株式会社"),
    ]:
        page = client.get(path)
        assert page.status_code == 200 and word in page.text, path

    tabs = sheets.build(conn, demo_paths.strategy)
    assert all(t["rows"] for t in tabs.values()), {k: len(v["rows"]) for k, v in tabs.items()}
    analysis = dict(tabs["営業分析"]["rows"])
    assert analysis["成約数"] == 1 and analysis["メール送信数"] == 5


def test_exports_go_to_a_separate_folder(demo_paths: Paths) -> None:
    assert demo_paths.exports.name == "demo-exports"
    assert get_paths(demo_paths.home).exports.name == "exports"


def test_demo_db_is_separate(home: Paths, demo_paths: Paths) -> None:
    conn = db.open_db(demo_paths.db)
    demo.seed(conn, demo_paths)
    real = db.open_db(home.db)
    assert real.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 0
    _ = sqlite3
