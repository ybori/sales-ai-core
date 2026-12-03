"""AI と会話して営業の設定を決める。本物の AI ツールの代わりに tests/fake/fake_ai.py を使う。"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from salesai import aichat, airun, aitools, rules, settings, strategy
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
    assert preview.startswith("株式会社サンプル商事 ご担当者様") and rules.BASIS_NOTE in preview
    assert "研修事業部\u3000" in preview  # 部署・役職は名前の前
    aichat.apply_stage(conn, chat, home.profile, home.strategy)
    assert strategy.list_templates(home.strategy)[0].body.startswith("{{company}} ご担当者様")
    assert settings.get(conn, "sender_title") == "研修事業部"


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
    """AI と話すだけで決める：まとめを確かめて保存すると、AI が次の話に自分で進む。"""
    from .conftest import set_sender

    set_sender(conn)
    client = TestClient(create_app(home, token="t"))
    r = client.get("/strategy/ai", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/settings")  # 未接続
    settings.set_value(conn, "ai_tool", "codex")
    page = client.get("/strategy/ai")
    assert page.status_code == 200 and "自社のこと" in page.text and "サイトがない" in page.text
    assert "思いつくままに" in page.text and "決まったこと" in page.text
    chat = aichat.latest_chat(conn)
    assert chat is not None
    h = {"X-CSRF-Token": "t"}
    runner = client.app.state.ai_runner  # type: ignore[attr-defined]
    client.post(f"/strategy/ai/{chat.id}/say", data={"text": "研修 中小企業向け"}, headers=h)
    runner.wait(20)
    part = client.get(f"/strategy/ai/{chat.id}/part").text
    # まとめ：出どころ（あなたの言葉・AI が補った・確かめてほしい）と理由が付く
    assert "中小企業向けの研修をしています。" in part and "AI のまとめ" in part
    assert "AI が補った" in part and "ひとことを文章にしました" in part
    assert "あなたの言葉" in part and "確かめてほしい" in part
    assert "これでいい（保存する）" in part
    # その場で直す → 「あなたが直した」になり、AI にも伝わる
    part = client.post(
        f"/strategy/ai/{chat.id}/field", data={"key": "results", "value": "年間120社"}, headers=h
    ).text
    assert "あなたが直した" in part and "AI にも伝えます" in part
    # 保存する → 版になり、AI が次の「狙う相手」に自分で進む（頼んだ言葉は会話に出さない）
    v0 = strategy.current_version(conn)
    part = client.post(f"/strategy/ai/{chat.id}/save", headers=h).text
    assert "保存しました（営業の設定 v" in part and strategy.current_version(conn) == v0 + 1
    assert "年間120社" in (home.strategy / "messaging.md").read_text("utf-8")
    assert "続けて「狙う相手」" not in part
    runner.wait(20)
    part = client.get(f"/strategy/ai/{chat.id}/part").text
    assert "自社のことを保存しました" in part
    assert "新卒の採用ページがある" in part  # 狙う相手のまとめ
    prompt = [json.loads(x) for x in fake.read_text("utf-8").splitlines() if '"prompt"' in x][-1]
    assert "続けて「狙う相手」" in prompt["prompt"]
    # 保存するものがないときは断る（狙う相手の案を保存してから、もう一度）
    client.post(f"/strategy/ai/{chat.id}/save", headers=h)
    runner.wait(20)
    while aichat.pending_keys(aichat.get_chat(conn, chat.id)):
        client.post(f"/strategy/ai/{chat.id}/save", headers=h)
        runner.wait(20)
    again = client.post(f"/strategy/ai/{chat.id}/save", headers=h)
    assert "保存できるまとめがありません" in again.text
    assert client.get("/strategy/ai/9999/part").status_code == 404
    # 営業の設定のメニューは、AI と話して決める画面へ
    assert 'href="/strategy/ai" class="on"' in client.get("/strategy/ai").text


def test_one_summary_holds_every_unsaved_item(
    home: Paths, conn: sqlite3.Connection, fake: Path
) -> None:
    """まとめは1つだけ。どの返事で出た案でも、まだ保存していない欄はすべて最新のまとめに入る。"""
    chat = aichat.start_chat(conn, "claude", home.strategy)
    for text in (
        '一つ目\n<<<提案\n{"business": {"value": "A", "from": "ai", "why": "x"},'
        ' "categories": {"value": "飲食店 / 美容室", "from": "you"}}\n提案>>>',
        '二つ目\n<<<提案\n{"results": {"value": "8社", "from": "you"}}\n提案>>>',
    ):
        mid = aichat.add_message(conn, chat.id, "ai", "")
        reply, prop, _ch, meta = aichat.parse_reply_meta(text)
        conn.execute(
            "UPDATE ai_chat_messages SET text = ?, proposal = ? WHERE id = ?",
            (reply, json.dumps(meta), mid),
        )
        for k, v in prop.items():
            chat.draft[k], chat.status[k] = v, "ai"
        conn.commit()
    msgs = aichat.with_cards(chat, aichat.messages(conn, chat.id))
    cards = [m["card"] for m in msgs if m.get("card")]
    assert len(cards) == 1 and msgs[-1]["card"] is cards[0]
    rows = {r["key"]: r for r in cards[0]["rows"]}
    assert set(rows) == {"business", "results", "categories"}
    assert rows["business"]["why"] == "x" and rows["results"]["from"] == "you"
    assert rows["categories"]["shown"] == "飲食店 / 美容室"
    assert cards[0]["title"] == "自社のこと・狙う相手"
    # 保存すると、名前のない区分には内部の名前が付き、検査に通る
    runner = airun.Runner(home.db, home.home)
    aichat.save_card(conn, runner, chat, home.profile, home.strategy)
    runner.wait(20)
    cats = strategy.categories(home.strategy)
    assert cats["c1"] == "飲食店" and cats["c2"] == "美容室" and "school" not in cats
    assert aichat.pending_keys(chat) == [] and chat.stage == 1
    saved = [m for m in aichat.messages(conn, chat.id) if m["role"] == "saved"]
    assert saved and "自社のこと・狙う相手を保存しました" in saved[0]["text"]
    with pytest.raises(ValidationError):
        aichat.save_card(conn, runner, chat, home.profile, home.strategy)  # もう保存するものがない
    assert aichat.parse_reply_meta('x<<<提案\n{"regions": "全国"}\n提案>>>')[3] == {
        "regions": {"from": "ai", "why": ""}
    }


def test_mail_is_drafted_from_target_and_improved_by_talking(
    home: Paths, conn: sqlite3.Connection, fake: Path
) -> None:
    """文面：AI の案を会話で直し、自分でも直せる。文面の型の画面からも相談できる。"""
    from .test_navigation import _ready

    _ready(conn)  # 送信者情報・送信アドレス・AI ツール（claude）
    client = TestClient(create_app(home, token="t"))
    runner = client.app.state.ai_runner  # type: ignore[attr-defined]
    h = {"X-CSRF-Token": "t"}
    # 文面の型の画面から「AI と話して直す」→ 文面の段階で、AI に案を頼む（頼んだ言葉は出さない）
    assert "/strategy/ai?focus=mail" in client.get("/templates").text
    r = client.get("/strategy/ai?focus=mail", follow_redirects=False)
    assert r.headers["location"] == "/strategy/ai"
    runner.wait(20)
    chat = aichat.latest_chat(conn)
    assert chat is not None and chat.stage == aichat.MAIL_STAGE
    prompt = [json.loads(x) for x in fake.read_text("utf-8").splitlines() if '"prompt"' in x][-1]
    assert "もっと良くしたい" in prompt["prompt"] and "今の段階：文面と署名" in prompt["prompt"]
    page = client.get("/strategy/ai").text
    assert "送られるメールの見本" in page and "研修のご案内です。" in page
    assert "もっと短く" in page and "もっと良くしたい" not in page  # 直すための言葉のボタン
    # 会話で直す → まとめの「文面の型」が新しい案になる（署名はそのまま、まとめは1つ）
    client.post(f"/strategy/ai/{chat.id}/say", data={"text": "もっと短く"}, headers=h)
    runner.wait(20)
    page = client.get(f"/strategy/ai/{chat.id}/part").text
    assert "短いご案内です。" in page and "本文を半分にしました" in page
    assert "研修のご案内です。" not in page and "研修事業部" in page
    assert page.count("これでいい（保存する）") == 1
    # 保存すると、文面の型が書き換わり、そろったら「そろいました」は1回だけ出る
    client.post(f"/strategy/ai/{chat.id}/save", headers=h)
    assert strategy.list_templates(home.strategy)[0].body.startswith(
        "{{company}} ご担当者様\n\n短いご案内です。"
    )
    done = [m for m in aichat.messages(conn, chat.id) if m["role"] == "done"]
    assert len(done) <= 1
    # 自分で直す（決まったことから直して保存）
    chat = aichat.get_chat(conn, chat.id)
    r = client.post(
        f"/strategy/ai/{chat.id}/fix",
        data={"key": "template", "value": "{{company}} 様\n\n自分で直した本文です。"},
        headers=h,
    )
    assert "直して保存しました" in r.text
    assert "自分で直した本文です。" in strategy.list_templates(home.strategy)[0].body


def test_mail_chat_from_templates_screen_edits_the_open_template(
    home: Paths, conn: sqlite3.Connection, fake: Path
) -> None:
    """型が複数あるとき、「文面の型」の画面で開いていた型を AI と直し、その型に保存する。"""
    from .test_navigation import _ready

    _ready(conn)
    client = TestClient(create_app(home, token="t"))
    runner = client.app.state.ai_runner  # type: ignore[attr-defined]
    file, _ = strategy.save_template(
        conn,
        home.profile,
        home.strategy,
        file=None,
        name="ジム向け",
        target="ジム",
        body="{{company}} 様\n\nジムの型です。",
    )
    default_before = (home.strategy / "templates" / "default.md").read_text("utf-8")
    page = client.get(f"/templates?file={file}").text
    assert f"/strategy/ai?focus=mail&amp;file={file}" in page
    client.get(f"/strategy/ai?focus=mail&file={file}", follow_redirects=False)
    runner.wait(20)
    chat = aichat.latest_chat(conn)
    assert chat is not None and chat.draft[aichat.TEMPLATE_FILE_KEY] == file
    notes = [m["text"] for m in aichat.messages(conn, chat.id) if m["role"] == "note"]
    assert "文面の型「ジム向け」を直します" in notes
    prompt = [json.loads(x) for x in fake.read_text("utf-8").splitlines() if '"prompt"' in x][-1]
    assert "ジムの型です。" in prompt["prompt"]
    r = client.post(
        f"/strategy/ai/{chat.id}/fix",
        data={"key": "template", "value": "{{company}} 様\n\n直したジムの型です。"},
        headers={"X-CSRF-Token": "t"},
    )
    assert "直して保存しました" in r.text
    saved = {t.file: t for t in strategy.list_templates(home.strategy)}
    assert saved[file].body.endswith("直したジムの型です。") and saved[file].target == "ジム"
    assert (home.strategy / "templates" / "default.md").read_text("utf-8") == default_before
    # 別の型を開いて頼み直すと、その型の今の本文から始める
    client.get("/strategy/ai?focus=mail&file=default.md", follow_redirects=False)
    runner.wait(20)
    chat = aichat.get_chat(conn, chat.id)
    assert chat.draft[aichat.TEMPLATE_FILE_KEY] == "default.md"
    assert chat.draft["template"] == saved["default.md"].body.strip()


def test_chat_tells_ai_how_to_read_a_url_and_not_to_guess() -> None:
    """URL を渡されたら Web を開く機能で読み、開けなければ推測せずに伝える。"""
    from salesai import airun

    for word in ("WebFetch", "web_search", "curl", "推測して書かない", "貼ってもらう"):
        assert word in airun.URL_RULE
    chat = aichat.Chat(1, "codex", 0, "", {}, {})
    assert airun.URL_RULE in aichat.build_prompt(chat, "https://example.jp/ を見て", [])
    # 読むだけの形は変えない（Codex に書き込みやシェルの通信を許さない）
    argv = airun.build_command("codex", ["codex"], Path("."), readonly=True)
    assert "read-only" in argv and not any("network_access" in a for a in argv)
