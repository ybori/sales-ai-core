"""導線：AI の作業から結果へ、ホームの依頼の確かめ。"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from salesai import accounts, airun, drafts, settings, strategy
from salesai.clock import iso
from salesai.paths import Paths
from salesai.web.server import create_app
from tests.conftest import add_lead, set_sender


def _ready(conn: sqlite3.Connection) -> None:
    set_sender(conn)
    accounts.add_account(
        conn,
        address="me@sender.example",
        password="pw",
        host="smtp.example.jp",
        port=587,
        security="starttls",
    )
    settings.set_value(conn, "ai_tool", "claude")


def _run(
    conn: sqlite3.Connection, task: str, status: str, error: str = "", days_ago: int = 0
) -> int:
    now = datetime.now(UTC) - timedelta(days=days_ago)
    with conn:
        cur = conn.execute(
            "INSERT INTO ai_runs(tool, task, label, status, started_at, finished_at, error, screen)"
            " VALUES ('claude', ?, ?, ?, ?, ?, ?, 'ホーム')",
            (
                task,
                airun.TASKS[task][0],
                status,
                iso(now - timedelta(hours=1)),
                iso(now + timedelta(hours=1)),
                error,
            ),
        )
    return int(cur.lastrowid or 0)


def test_run_page_links_to_what_it_made(home: Paths, conn: sqlite3.Connection) -> None:
    _ready(conn)
    old = add_lead(conn, 1)
    conn.execute(
        "UPDATE leads SET created_at = ? WHERE id = ?",
        (iso(datetime.now(UTC) - timedelta(days=3)), old["id"]),
    )
    conn.commit()
    run_id = _run(conn, "collect", "done")
    new = [add_lead(conn, i) for i in (2, 3)]
    drafts.put_draft(
        conn, {"lead_id": new[0]["id"], "subject": "件名", "body": "本文"}, strategy.Limits(20, 100)
    )
    (home.strategy / "templates" / "x.md").write_text("---\nname: x\n---\n{{company}}\n", "utf-8")
    v = strategy.commit(conn, home.profile, home.strategy, "AI が足した")
    client = TestClient(create_app(home, token="t"))

    page = client.get(f"/ai/runs/{run_id}").text
    assert "登録 2（送信対象" in page and "下書き 1" in page and f"営業の設定を v{v} に変更" in page
    assert "登録したリード 2 件をリストで見る" in page and 'href="/queue"' in page
    assert 'href="/history"' in page
    # AI の作業の画面では、メニューの「ホーム」を選んだ状態にする（設定ではない）
    assert 'href="/home" class="on"' in page and 'href="/settings" class="on"' not in page
    # リストへ：この作業で増えた分だけ、新しい順で出る
    link = page.split('href="/leads?since=', 1)[1].split('"', 1)[0].replace("&amp;", "&")
    lst = client.get("/leads?since=" + link).text
    assert "AI の作業で登録した相手だけを表示しています" in lst
    assert new[0]["company"] in lst and new[1]["company"] in lst and old["company"] not in lst
    assert lst.index(new[1]["company"]) < lst.index(new[0]["company"])  # 新しい順
    # ホームの「最近の依頼」にも、結果が出る
    home_page = client.get("/home").text
    assert "登録 2（送信対象" in home_page


def test_failed_run_points_to_ai_settings_and_reports_link(
    home: Paths, conn: sqlite3.Connection
) -> None:
    _ready(conn)
    client = TestClient(create_app(home, token="t"))
    bad = _run(conn, "collect", "error", "ログインが切れています")
    page = client.get(f"/ai/runs/{bad}").text
    assert "AI ツールの接続を確かめる" in page and 'href="/ai"' in page
    rep = _run(conn, "report", "done")
    page = client.get(f"/ai/runs/{rep}").text
    assert 'href="/report"' in page and "レポートを見る" in page
    nothing = _run(conn, "draft", "done", days_ago=10)
    assert "増えたものや変わったものはありませんでした" in client.get(f"/ai/runs/{nothing}").text


def test_home_tasks_ask_before_starting(home: Paths, conn: sqlite3.Connection) -> None:
    _ready(conn)
    page = TestClient(create_app(home, token="t")).get("/home").text
    assert page.count('onsubmit="return !this.dataset.confirm || confirm(') >= 2
    assert "AI がリストを集めます" in page and "承認するまで送られません" in page


def test_home_recent_work_leaves_out_conversation_turns(
    home: Paths, conn: sqlite3.Connection
) -> None:
    """営業の設定の会話や、右下の AI への質問の1回ごとは、ホームの最近の作業に出さない。"""
    _ready(conn)
    for task, label in (
        ("chat", "営業の設定を AI と決める"),
        ("ask", "AI に質問"),
        ("collect", "リストを集める"),
    ):
        conn.execute(
            "INSERT INTO ai_runs(tool, task, label, status, started_at)"
            " VALUES ('claude', ?, ?, 'done', '2026-11-30T00:00:00Z')",
            (task, label),
        )
    page = TestClient(create_app(home, token="t")).get("/home").text
    start = page.index("最近の AI の作業")
    recent = page[start : page.index("</table>", start)]
    assert "リストを集める" in recent
    assert "営業の設定を AI と決める" not in recent and "AI に質問" not in recent
