from __future__ import annotations

import shutil
import sqlite3
import subprocess
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import keyring
import keyring.backend
import pytest

from salesai import db, settings
from salesai.paths import Paths, get_paths

ROOT = Path(__file__).resolve().parents[1]

#: 2026-11-30（月）10:00 JST = 01:00 UTC。送信時間帯の中
WEEKDAY_MORNING = datetime(2026, 11, 30, 1, 0, tzinfo=UTC)


class MemoryKeyring(keyring.backend.KeyringBackend):
    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.store: dict[tuple[str, str], str] = {}

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def delete_password(self, service: str, username: str) -> None:
        if (service, username) not in self.store:
            import keyring.errors

            raise keyring.errors.PasswordDeleteError(username)
        del self.store[(service, username)]


@pytest.fixture(autouse=True)
def memory_keyring() -> Iterator[MemoryKeyring]:
    previous = keyring.get_keyring()
    kr = MemoryKeyring()
    keyring.set_keyring(kr)
    yield kr
    keyring.set_keyring(previous)


@pytest.fixture(autouse=True, scope="session")
def chromium_path() -> None:
    """この環境に入っている Chromium を使う（CI では playwright install で入れたものを使う）。"""
    import os

    bundled = Path("/opt/pw-browsers/chromium")
    if "SALESAI_CHROMIUM_PATH" not in os.environ and bundled.exists():
        os.environ["SALESAI_CHROMIUM_PATH"] = str(bundled)


@pytest.fixture(autouse=True)
def no_real_ai_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    """テストでは本物の AI ツール（claude・codex）を呼ばない。呼ぶと失敗する代わりのコマンドにする。

    AI ツールを使うテストは、tests/fake/fake_ai.py をこの環境変数で指定し直す。
    """
    import json
    import sys

    from salesai import aitools

    refuse = [
        sys.executable,
        "-c",
        "import sys; sys.exit('テストでは本物の AI ツールを呼びません')",
    ]
    for tool in aitools.TOOLS:
        monkeypatch.setenv(aitools.CMD_ENV.format(tool.upper()), json.dumps(refuse))


@pytest.fixture(autouse=True)
def terms_agreed(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """テストでは利用条件に同意済みとする（同意そのものは tests/test_terms.py で確かめる）。"""
    if request.node.get_closest_marker("real_terms"):
        return
    from salesai import terms

    monkeypatch.setattr(terms, "agreed", lambda conn: True)


@pytest.fixture(autouse=True)
def published_pages(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """テストでは、メールの掲載ページの確認（外部への通信）を「確認できた」に差し替える。

    掲載ページの確認そのものは tests/test_pagecheck.py で確かめる（@pytest.mark.real_pagecheck）。
    """
    if request.node.get_closest_marker("real_pagecheck"):
        return
    from salesai import pagecheck

    monkeypatch.setattr(
        pagecheck, "check", lambda url, email, fetcher=None: pagecheck.PageCheck(True)
    )

    def offline(url: str, deadline: float) -> str:
        raise OSError("テストでは通信しない")

    monkeypatch.setattr(pagecheck, "fetch_public", offline)

    def unreadable(url: str) -> str:
        raise OSError("テストでは通信しない")

    # メモと証拠の照合も、ページを読まない（読めないページは、確かめずに通す）
    monkeypatch.setattr(pagecheck, "read_page", unreadable)

    def unreadable_page(url: str) -> tuple[str, str]:
        raise OSError("テストでは通信しない")

    monkeypatch.setattr(pagecheck, "fetch_page", unreadable_page)


@pytest.fixture(autouse=True)
def drafts_without_setup(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """テストでは、文面を作る前の設定（送信者情報・提供サービス）を求めない（test_readiness.py）。"""
    if request.node.get_closest_marker("real_readiness"):
        return
    from salesai import readiness

    monkeypatch.setattr(readiness, "REQUIRED", False)


@pytest.fixture(autouse=True)
def precheck_not_required(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """テストでは、登録の前の下調べを求めない（test_collect_quality.py で確かめる）。"""
    if request.node.get_closest_marker("real_precheck_rule"):
        return
    from salesai import leads

    monkeypatch.setattr(leads, "PRECHECK_REQUIRED", False)


class FakeClock:
    def __init__(self, start: datetime = WEEKDAY_MORNING) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)

    def sleep(self, seconds: float) -> None:
        self.advance(seconds)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def _git(home: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(home), *args], check=True, capture_output=True)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Paths:
    """strategy/ と skills/ を持つ、git 管理された作業ディレクトリ。"""
    h = tmp_path / "home"
    h.mkdir()
    shutil.copytree(ROOT / "profile.example", h / "profile.example")
    if (ROOT / "skills").is_dir():
        shutil.copytree(ROOT / "skills", h / "skills")
    (h / ".gitignore").write_text("data/\n.claude/\n.agents/\nprofile/\n", encoding="utf-8")
    _git(h, "init", "-q", "-b", "main")
    _git(h, "config", "user.email", "test@example.com")
    _git(h, "config", "user.name", "test")
    _git(h, "config", "commit.gpgsign", "false")
    _git(h, "add", "-A")
    _git(h, "commit", "-q", "-m", "init")
    monkeypatch.setenv("SALESAI_HOME", str(h))
    monkeypatch.delenv("SALESAI_PROFILE", raising=False)
    paths = get_paths(h)
    from salesai import strategy

    strategy.ensure_profile(paths.profile, paths.profile_example)
    return paths


@pytest.fixture
def conn(home: Paths) -> Iterator[sqlite3.Connection]:
    c = db.open_db(home.db)
    from salesai import strategy

    strategy.ensure_profile(home.profile, home.profile_example)
    strategy.ensure_baseline(c, home.profile)
    yield c
    c.close()


def set_sender(conn: sqlite3.Connection) -> None:
    for k, v in {
        "sender_name": "山田 太郎",
        "sender_company": "テスト株式会社",
        "sender_address": "東京都千代田区1-1-1",
        "sender_contact": "03-0000-0000 / info@sender.example",
    }.items():
        settings.set_value(conn, k, v)


#: 見本の営業の設定の足切り・除外の条件（どれも当てはまらない）
NOT_EXCLUDED = [
    {"condition": "大手チェーン・上場企業・その子会社", "met": False},
    {"condition": "求人サイト・まとめサイト・口コミサイトそのもの", "met": False},
    {"condition": "個人のブログ・SNS だけで、事業のサイトがない", "met": False},
]

#: 見本の営業の設定の優先条件（どれも未確認）
UNCHECKED = [
    {"condition": "経営者自身が SNS を発信している", "met": None},
    {"condition": "事業が安定して続いている", "met": None},
]


def add_lead(conn: sqlite3.Connection, n: int, **over: Any) -> dict[str, Any]:
    from salesai import leads

    obj: dict[str, Any] = {
        "company": f"株式会社テスト{n}",
        "url": f"https://www.company{n}.example.jp/",
        "source_url": f"https://www.company{n}.example.jp/about",
        "email": f"info@company{n}.example.jp",
        "email_source_url": f"https://www.company{n}.example.jp/contact",
        "industry": "製造業",
        "region": "東京都",
        "memo": f"2026年に精密板金の新工場を開設（https://www.company{n}.example.jp/news/）",
        "business": "精密板金加工",
    }
    obj.update(over)
    return leads.add_lead(conn, leads.parse_input(obj))


def add_approved_draft(conn: sqlite3.Connection, n: int, **lead_over: Any) -> dict[str, Any]:
    from salesai import drafts, strategy

    lead = add_lead(conn, n, **lead_over)
    limits = strategy.Limits(40, 500)
    d = drafts.put_draft(
        conn, {"lead_id": lead["id"], "subject": f"件名{n}", "body": f"本文{n}です。"}, limits
    )
    return drafts.approve(conn, d["id"])
