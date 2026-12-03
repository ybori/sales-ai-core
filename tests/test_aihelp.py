"""右下の AI：その場で続けて話す。質問には読むだけで答え、作業は確かめてから行う。"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from salesai import aihelp, airun, aitools, settings, strategy
from salesai.paths import Paths
from salesai.web.server import create_app

FAKE = Path(__file__).parent / "fake" / "fake_ai.py"


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    log = tmp_path / "ai.log"
    for tool in aitools.TOOLS:
        monkeypatch.setenv(
            aitools.CMD_ENV.format(tool.upper()), json.dumps([sys.executable, str(FAKE)])
        )
    monkeypatch.setenv("FAKE_AI_LOG", str(log))
    return log


def _calls(log: Path) -> list[dict[str, object]]:
    return [json.loads(x) for x in log.read_text("utf-8").splitlines()]


@pytest.mark.parametrize("tool", aitools.TOOLS)
def test_answers_in_place_read_only_and_acts_only_after_confirming(
    tool: str, home: Paths, conn: sqlite3.Connection, fake: Path
) -> None:
    settings.set_value(conn, "ai_tool", tool)
    client = TestClient(create_app(home, token="t"))
    runner = client.app.state.ai_runner  # type: ignore[attr-defined]
    before = strategy.current_version(conn)

    # 1. 案を求める → 読むだけの形で動き、答えはその場の会話に出る（別の画面に移らない）
    r = client.post(
        "/ai/help/say",
        data={"text": "メールの文章を複数案出して", "screen": "文面の型（/templates）"},
        headers={"X-CSRF-Token": "t"},
    )
    # 答えが速く返ることもあるので、送った言葉がその場に出たことで確かめる
    assert r.status_code == 200 and "メールの文章を複数案出して" in r.text
    runner.wait(20)
    part = client.get("/ai/help/part").text
    assert "メールの文章を複数案出して" in part and "案は3つです" in part
    assert "この内容で実行する" not in part
    calls = _calls(fake)
    args = [c["args"] for c in calls if "args" in c][-1]
    if tool == "claude":
        allowed = args[args.index("--allowedTools") + 1]
        assert "Edit" not in allowed and "Write" not in allowed and "Bash" not in allowed
    else:
        assert args[args.index("--sandbox") + 1] == "read-only"
    prompt = [c["prompt"] for c in calls if "prompt" in c][-1]
    assert "今は読むだけです" in prompt and "## 文面の型" in prompt  # 今の状態の写しを添える
    assert (
        "（templates/default.md・すべての相手）" in prompt
    )  # 型のファイル名も（直す・消すとき用）
    assert airun.URL_RULE in prompt  # URL の開き方と、開けないときに推測しないこと
    assert "「文面の型（/templates）」の画面" in prompt
    assert strategy.current_version(conn) == before  # 何も変えていない

    # 2. 保存を頼む → AI は確かめるだけ。続きの会話として送る
    client.post("/ai/help/say", data={"text": "それを保存して"}, headers={"X-CSRF-Token": "t"})
    runner.wait(20)
    part = client.get("/ai/help/part").text
    assert "さきほどの3案を、文面の型として保存する" in part and "この内容で実行する" in part
    args = [c["args"] for c in _calls(fake) if "args" in c][-1]
    assert "fake-help-1" in args  # 同じ会話の続き
    prompt = [c["prompt"] for c in _calls(fake) if "prompt" in c][-1]
    assert "## 文面の型" not in prompt  # 写しは会話の最初だけ

    # 3. 「この内容で実行する」を押したときだけ、書ける形で、同じ会話の続きで作業する
    thread = aihelp.latest_thread(conn)
    assert thread is not None
    mid = [m for m in aihelp.messages(conn, thread["id"]) if m["action"]][-1]["id"]
    r = client.post("/ai/help/do", data={"message_id": str(mid)}, headers={"X-CSRF-Token": "t"})
    # 作業が速く終わることもあるので、押した記録で確かめる
    assert "「この内容で実行する」を押しました" in r.text
    runner.wait(20)
    part = client.get("/ai/help/part").text
    assert "保存しました" in part and "作業の記録" in part
    args = [c["args"] for c in _calls(fake) if "args" in c][-1]
    assert "fake-help-1" in args
    if tool == "claude":
        assert "Write(profile/strategy/**)" in args[args.index("--allowedTools") + 1]
    else:
        assert args[args.index("--sandbox") + 1] == "workspace-write"
    prompt = [c["prompt"] for c in _calls(fake) if "prompt" in c][-1]
    assert "さきほどの3案を、文面の型として保存する" in prompt
    # 同じ作業は2回頼めない
    r = client.post("/ai/help/do", data={"message_id": str(mid)}, headers={"X-CSRF-Token": "t"})
    assert "もう頼みました" in r.text

    # 会話が先に進んだら、前に確かめた作業は実行できない
    client.post("/ai/help/say", data={"text": "それを保存して"}, headers={"X-CSRF-Token": "t"})
    runner.wait(20)
    client.post("/ai/help/say", data={"text": "やっぱり別の話です"}, headers={"X-CSRF-Token": "t"})
    runner.wait(20)
    part = client.get("/ai/help/part").text
    old_mid = [m for m in aihelp.messages(conn, thread["id"]) if m["action"]][-1]["id"]
    assert "前に確かめた作業です" in part
    r = client.post("/ai/help/do", data={"message_id": str(old_mid)}, headers={"X-CSRF-Token": "t"})
    assert "会話が先に進んでいる" in r.text

    # 4. 新しい会話
    r = client.post("/ai/help/new", headers={"X-CSRF-Token": "t"})
    assert (
        "案は3つです" not in r.text
        and "答えるだけで、何も変えません" in r.text
        and "あなたが確認してから実行します" in r.text
    )


def test_guards(home: Paths, conn: sqlite3.Connection, fake: Path) -> None:
    settings.set_value(conn, "ai_tool", "claude")
    client = TestClient(create_app(home, token="t"))
    r = client.post("/ai/help/say", data={"text": "  "}, headers={"X-CSRF-Token": "t"})
    assert "AI に伝えることを書いてください" in r.text
    r = client.post("/ai/help/do", data={"message_id": "999"}, headers={"X-CSRF-Token": "t"})
    assert "実行できる作業がありません" in r.text
    assert aihelp.parse_reply('はい\n<<<実行\n{"do": "x"}\n実行>>>') == ("はい", "x")
    assert aihelp.parse_reply("はい") == ("はい", "")
    # AI ツールを替えたら、新しい会話になる（会話の続きは同じツールでしかできない）
    t1 = aihelp.current_thread(conn, "claude")
    assert aihelp.current_thread(conn, "claude")["id"] == t1["id"]
    assert aihelp.current_thread(conn, "codex")["id"] != t1["id"]


def test_history_rollback_button(home: Paths, conn: sqlite3.Connection) -> None:
    """変更の履歴から、前の版に戻せる（AI に頼まなくてよい）。"""
    from salesai import accounts

    from .conftest import set_sender

    set_sender(conn)
    accounts.add_account(
        conn,
        address="me@sender.example",
        kind="smtp",
        password="pw",
        host="smtp.example.jp",
        port=587,
        security="starttls",
    )
    client = TestClient(create_app(home, token="t"))
    strategy.ensure_baseline(conn, home.profile)
    v1 = strategy.current_version(conn)
    t = home.strategy / "templates"
    (t / "extra.md").write_text("---\nname: 追加\n---\n{{company}} ご担当者様\n", "utf-8")
    v2 = strategy.commit(conn, home.profile, home.strategy, "AI が型を足した")
    page = client.get("/history").text
    assert "この版に戻す" in page and f'name="version" value="{v1}"' in page
    r = client.post(
        "/history/rollback", data={"version": str(v1), "csrf_token": "t"}, follow_redirects=False
    )
    assert "msg=" in r.headers["location"]
    assert strategy.current_version(conn) == v1 and not (t / "extra.md").exists()
    # 戻したあとも、新しい版はそのまま残り、また戻せる
    assert f'name="version" value="{v2}"' in client.get("/history").text
    r = client.post(
        "/history/rollback", data={"version": "999", "csrf_token": "t"}, follow_redirects=False
    )
    assert "error=" in r.headers["location"]


def test_waiting_updates_only_one_line(home: Paths, conn: sqlite3.Connection, fake: Path) -> None:
    """考えている間は1行だけを書き換え、答えが出たら全体を1回だけ読み直させる（ちらつかない）。"""
    settings.set_value(conn, "ai_tool", "claude")
    client = TestClient(create_app(home, token="t"))
    h = {"X-CSRF-Token": "t"}
    part = client.post("/ai/help/say", data={"text": "こんにちは"}, headers=h).text
    assert 'hx-get="/ai/help/thinking"' in part and 'hx-trigger="load delay:2s"' not in part
    assert 'hx-trigger="aihelp-refresh from:body"' in part
    client.app.state.ai_runner.wait(20)  # type: ignore[attr-defined]
    r = client.get("/ai/help/thinking")
    assert r.text == "" and r.headers.get("HX-Trigger") == "aihelp-refresh"
    # 答えが出たあとの全体には、待つための読み直しが残らない
    assert 'hx-get="/ai/help/thinking"' not in client.get("/ai/help/part").text


def test_setup_chat_waiting_updates_only_one_line(
    home: Paths, conn: sqlite3.Connection, fake: Path
) -> None:
    from salesai import aichat

    settings.set_value(conn, "ai_tool", "claude")
    client = TestClient(create_app(home, token="t"))
    client.get("/strategy/ai")
    chat = aichat.latest_chat(conn)
    assert chat is not None
    h = {"X-CSRF-Token": "t"}
    part = client.post(f"/strategy/ai/{chat.id}/say", data={"text": "研修"}, headers=h).text
    assert f'hx-get="/strategy/ai/{chat.id}/thinking"' in part
    assert 'hx-trigger="load delay:2s"' not in part and "言葉で直してもらう" not in part
    client.app.state.ai_runner.wait(20)  # type: ignore[attr-defined]
    r = client.get(f"/strategy/ai/{chat.id}/thinking")
    assert r.text == "" and r.headers.get("HX-Trigger") == "aiset-refresh"


def test_page_the_user_wrote_is_read_and_passed_to_ai(
    home: Paths, conn: sqlite3.Connection, fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """利用者が書いた URL のページを読み、資料として依頼文に添える（読めなくても相談は続く）。"""
    from salesai import pagecheck

    settings.set_value(conn, "ai_tool", "codex")
    client = TestClient(create_app(home, token="t"))
    runner = client.app.state.ai_runner  # type: ignore[attr-defined]

    def say(text: str) -> str:
        client.post("/ai/help/say", data={"text": text}, headers={"X-CSRF-Token": "t"})
        runner.wait(20)
        client.get("/ai/help/part")
        return str([c["prompt"] for c in _calls(fake) if "prompt" in c][-1])

    monkeypatch.setattr(pagecheck, "fetch_public", lambda url, deadline: "<p>研修の会社です</p>")
    prompt = say("https://sample.example.jp/ を見て")
    assert "研修の会社です" in prompt and "<<<ページ" in prompt
    assert "<<<ページ" not in say("URL なしの質問")

    def boom(text: str, stopped: object = None) -> str:
        raise RuntimeError("x")

    monkeypatch.setattr(pagecheck, "read_for_chat", boom)
    assert "<<<ページ" not in say("https://sample.example.jp/ をもう一度")
    run = conn.execute("SELECT status FROM ai_runs ORDER BY id DESC LIMIT 1").fetchone()
    assert run["status"] == "done"


def test_reading_pages_can_be_stopped(
    home: Paths, conn: sqlite3.Connection, fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from salesai import pagecheck

    settings.set_value(conn, "ai_tool", "codex")
    client = TestClient(create_app(home, token="t"))
    runner = client.app.state.ai_runner  # type: ignore[attr-defined]
    started, go = threading.Event(), threading.Event()

    def slow(text: str, stopped: object = None) -> str:
        started.set()
        go.wait(10)
        return ""

    monkeypatch.setattr(pagecheck, "read_for_chat", slow)
    client.post(
        "/ai/help/say", data={"text": "https://a.example.jp/"}, headers={"X-CSRF-Token": "t"}
    )
    assert started.wait(10) and runner.stop()
    go.set()
    runner.wait(20)
    run = conn.execute("SELECT status FROM ai_runs ORDER BY id DESC LIMIT 1").fetchone()
    assert run["status"] == "stopped" and not fake.exists()
