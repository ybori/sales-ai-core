"""AI と会話して営業の設定を決める。本物の AI ツールの代わりに tests/fake/fake_ai.py を使う。"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from salesai import aichat, airun, aitools, settings, strategy
from salesai.errors import ValidationError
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


def _turn(
    conn: sqlite3.Connection, runner: airun.Runner, chat: aichat.Chat, text: str
) -> aichat.Chat:
    aichat.say(conn, runner, chat, text)
    runner.wait(20)
    return aichat.refresh(conn, chat)


@pytest.mark.parametrize("tool", aitools.TOOLS)
def test_conversation_four_stages(
    tool: str, home: Paths, conn: sqlite3.Connection, fake: Path
) -> None:
    from .conftest import set_sender

    set_sender(conn)
    runner = airun.Runner(home.db, home.home)
    chat = aichat.start_chat(conn, tool, home.strategy)
    msgs = aichat.messages(conn, chat.id)
    assert msgs[0]["role"] == "ai" and "サイトがない" in msgs[0]["choices"]

    # 1. 自社のこと：AI の案が「決まった内容」に入り、会話の番号を覚える
    chat = _turn(conn, runner, chat, "サイトがない")
    assert chat.draft["business"] == "中小企業向けの研修をしています。"
    assert chat.status["business"] == "ai" and chat.session_ref.startswith("fake-")
    last = aichat.messages(conn, chat.id)[-1]
    assert last["text"] == "案を右に入れました。" and "<<<提案" not in last["text"]
    assert last["choices"] == ["実績はない", "年間120社"]

    # 人が直接直す → 状態が「あなたが直した」になり、次に話しかけたとき AI に伝わる
    chat = aichat.edit_field(conn, chat, "results", "年間120社（社名は出さない）")
    assert chat.status["results"] == "edited"
    assert aichat.messages(conn, chat.id)[-1]["role"] == "note"
    chat = _turn(conn, runner, chat, "これでお願いします")
    assert aichat.messages(conn, chat.id)[-1]["text"].startswith("直した内容を受け取りました")
    calls = [json.loads(x) for x in fake.read_text("utf-8").splitlines()]
    prompts = [c["prompt"] for c in calls if "prompt" in c]
    assert "使える実績" in prompts[-1] and "年間120社（社名は出さない）" in prompts[-1]
    resumed = [c["args"] for c in calls if "args" in c][-1]
    assert ("--resume" in resumed or "resume" in resumed) and chat.session_ref in resumed
    # 会話では、ファイルを書かせない（読むことと Web の閲覧だけ）
    if tool == "claude":
        allowed = resumed[resumed.index("--allowedTools") + 1]
        assert "Edit" not in allowed and "Bash" not in allowed
    else:
        assert resumed[resumed.index("--sandbox") + 1] == "read-only"

    v0 = strategy.current_version(conn)
    version = aichat.apply_stage(conn, chat, home.profile, home.strategy)
    assert version == v0 + 1 and aichat.unsaved(chat) == []
    messaging = (home.strategy / "messaging.md").read_text("utf-8")
    assert (
        "中小企業向けの研修をしています。" in messaging
        and "年間120社（社名は出さない）" in messaging
    )

    # 2. 狙う相手
    chat = aichat.set_stage(conn, chat, 1)
    assert "営業したい相手" in aichat.messages(conn, chat.id)[-1]["text"]
    chat = _turn(conn, runner, chat, "新卒を採る会社。東京と神奈川。")
    aichat.apply_stage(conn, chat, home.profile, home.strategy)
    assert strategy.regions(home.strategy) == ("東京都", "神奈川県")

    # 3. 探し方：Instagram の扱いと参考アカウントを、AI と話して決める
    chat = aichat.set_stage(conn, chat, 2)
    assert "手本" in aichat.messages(conn, chat.id)[-1]["text"]
    chat = _turn(conn, runner, chat, "Instagram がある相手を優先。手本は一緒に探して")
    prompt = [json.loads(x) for x in fake.read_text("utf-8").splitlines()][-1]["prompt"]
    assert "Instagram にログインしない" in prompt
    assert chat.draft["instagram"] == "優先" and chat.status["references"] == "ai"
    aichat.apply_stage(conn, chat, home.profile, home.strategy)
    assert strategy.instagram_rule(home.strategy) == "prefer"
    assert strategy.reference_accounts(home.strategy) == [
        "https://www.instagram.com/sample_training/"
    ]
    targeting = (home.strategy / "targeting.md").read_text("utf-8")
    assert "- 人事向けポータルの掲載一覧" in targeting and "- 上場企業" in targeting
    assert "ログインせず" in targeting  # 見出しの説明の文は残る

    # 4. 文面と署名：段階に入ると AI から案を出す。見本は送られる形（末尾の送信者情報つき）
    chat = aichat.set_stage(conn, chat, aichat.MAIL_STAGE)
    aichat.say(conn, runner, chat, aichat.DRAFT_REQUEST, show=False)
    runner.wait(20)
    chat = aichat.refresh(conn, chat)
    preview = aichat.mail_preview(conn, chat)
    assert preview.startswith("株式会社サンプル商事 ご担当者様") and "住所：" in preview
    assert "研修事業部" in preview
    aichat.apply_stage(conn, chat, home.profile, home.strategy)
    assert strategy.list_templates(home.strategy)[0].body.startswith("{{company}} ご担当者様")
    assert settings.get(conn, "sender_signature") == "研修事業部"


def test_parse_reply_and_guards(home: Paths, conn: sqlite3.Connection) -> None:
    text, proposal, choices = aichat.parse_reply(
        "了解です。\n<<<提案\n"
        '{"services": ["A", "B"], "unknown": "x", "choices": ["はい"]}\n提案>>>'
    )
    assert text == "了解です。" and proposal == {"services": "A\nB"} and choices == ["はい"]
    assert aichat.parse_reply("案なし") == ("案なし", {}, [])
    chat = aichat.start_chat(conn, "claude", home.strategy)
    with pytest.raises(ValidationError):
        aichat.edit_field(conn, chat, "password", "x")
    chat = aichat.set_stage(conn, chat, 1)
    chat = aichat.edit_field(conn, chat, "regions", "東京都、ニューヨーク")
    with pytest.raises(ValidationError):
        aichat.apply_stage(conn, chat, home.profile, home.strategy)


def test_web_flow(home: Paths, conn: sqlite3.Connection, fake: Path) -> None:
    client = TestClient(create_app(home, token="t"))
    r = client.get("/strategy/ai", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/settings")  # 未接続
    settings.set_value(conn, "ai_tool", "codex")
    page = client.get("/strategy/ai")
    assert page.status_code == 200 and "自社のこと" in page.text and "サイトがない" in page.text
    chat = aichat.latest_chat(conn)
    assert chat is not None
    h = {"X-CSRF-Token": "t"}
    part = client.post(f"/strategy/ai/{chat.id}/say", data={"text": "サイトがない"}, headers=h)
    assert "考えています" in part.text
    client.app.state.ai_runner.wait(20)  # type: ignore[attr-defined]
    part = client.get(f"/strategy/ai/{chat.id}/part")
    assert "AI の案" in part.text and "中小企業向けの研修" in part.text
    part = client.post(
        f"/strategy/ai/{chat.id}/field", data={"key": "results", "value": "実績なし"}, headers=h
    )
    assert "あなたが直した" in part.text and "AI にも伝えます" in part.text
    part = client.post(f"/strategy/ai/{chat.id}/apply", headers=h)
    assert "反映しました" in part.text
    part = client.post(f"/strategy/ai/{chat.id}/stage", data={"stage": "1"}, headers=h)
    assert "営業したい相手" in part.text
    assert client.get("/strategy/ai/9999/part").status_code == 404
