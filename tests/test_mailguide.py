"""新規開拓メールの決まりと、送る前の自動の点検。"""

from __future__ import annotations

import json
import sqlite3

import pytest

from salesai import aichat, cli, mailguide
from salesai.paths import Paths
from tests.conftest import add_lead

GOOD_BODY = (
    "株式会社サンプル工務店\nご担当者様\n\n初めてご連絡いたします。\n"
    "山田制作の山田と申します。工務店のホームページ作りと更新をお手伝いしております。\n\n"
    "貴社のサイトで、古民家の改修の事例を拝見しました。写真が丁寧で、お仕事ぶりが伝わってまいりました。\n\n"
    "事例の更新まで手が回らないというお声をよく伺います。同業の会社様のサイトもお手伝いしてまいりました。\n\n"
    "同業の事例と料金の目安をまとめた資料を、お送りしてもよろしいでしょうか。\n"
    "ご不要でしたら、ご返信には及びません。\n\n何卒よろしくお願いいたします。"
)


def test_good_mail_has_no_advice() -> None:
    assert mailguide.check("古民家の改修事例について", GOOD_BODY) == []


@pytest.mark.parametrize(
    ("subject", "body", "word"),
    [
        (
            "【重要】無料のご案内です！ぜひご覧ください。今だけの特別なお知らせ",
            GOOD_BODY,
            "件名が長め",
        ),
        ("無料診断のお知らせ", GOOD_BODY, "「無料」"),
        ("■事例のご紹介", GOOD_BODY, "飾り"),
        ("事例について", "いつもお世話になっております。" + GOOD_BODY, "お世話になっております"),
        ("事例について", GOOD_BODY + "\nご返信をお待ちしております。", "催促"),
        ("事例について", GOOD_BODY + "\n必ず成果が出ます。", "保証"),
        ("事例について", GOOD_BODY + "\n問い合わせが3倍になります。", "何倍"),
        ("事例について", GOOD_BODY + "あ" * 400, "本文が長め"),
        ("事例について", GOOD_BODY + "\n改善点を3つお送りします。", "偉そう"),
        ("事例について", "突然のご連絡失礼いたします。" + GOOD_BODY, "初めてご連絡いたします"),
        ("事例について", GOOD_BODY + "\nぜひ一度お会いしたく存じます。", "面談"),
    ],
)
def test_check_points_out(subject: str, body: str, word: str) -> None:
    assert any(word in a for a in mailguide.check(subject, body))


def test_guide_for_templates_asks_for_three_angles_and_self_check() -> None:
    g = mailguide.guide(for_template=True)
    assert "3つの案" in g and "出す前の点検" in g and "{{memo}} をそのまま差し込まない" in g
    # 日本の初めての取引先向け：名乗りを先に・欠点を指摘しない・断りやすい一文
    assert "初めてご連絡いたします" in g and "欠点" in g and "ご返信には及びません" in g
    assert "3つの案" not in mailguide.guide()


def test_mail_stage_prompt_carries_the_rules() -> None:
    chat = aichat.Chat(
        id=1, tool="claude", stage=aichat.MAIL_STAGE, session_ref="", draft={}, status={}
    )
    prompt = aichat.build_prompt(chat, "作って", [])
    assert "新規開拓メールの決まり" in prompt and "文面の型の作り方" in prompt
    chat.stage = 0
    assert "新規開拓メールの決まり" not in aichat.build_prompt(chat, "こんにちは", [])


def test_cli_guide_and_put_returns_advice(
    home: Paths, conn: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["--home", str(home.home), "--json", "draft", "guide"]) == 0
    assert "新規開拓メールの決まり" in json.loads(capsys.readouterr().out)["data"]["guide"]
    lead = add_lead(conn, 1)
    data = json.dumps({"lead_id": lead["id"], "subject": "【重要】ご案内", "body": GOOD_BODY})
    assert cli.main(["--home", str(home.home), "--json", "draft", "put", "--data", data]) == 0
    saved = json.loads(capsys.readouterr().out)["data"]["drafts"][0]
    assert any("重要" in a for a in saved["advice"])


def test_times_in_subject_is_flagged() -> None:
    assert any("何倍" in a for a in mailguide.check("問い合わせが3倍に", "本文"))


def test_guide_tells_how_to_introduce_yourself(
    home: Paths, conn: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    """送信者情報が空なら仮の名前を作らせず、決まっていればその名前で名乗らせる。"""
    from tests.conftest import set_sender

    assert cli.main(["--home", str(home.home), "--json", "draft", "guide"]) == 0
    out = json.loads(capsys.readouterr().out)["data"]
    assert out["sender"] == {"company": "", "name": ""}
    assert "仮の名前" in out["guide"] and "と申します。」と書く" not in out["guide"]
    set_sender(conn)
    assert cli.main(["--home", str(home.home), "--json", "draft", "guide"]) == 0
    out = json.loads(capsys.readouterr().out)["data"]
    assert "「テスト株式会社の山田 太郎と申します。」と書く" in out["guide"]


def test_intro_is_compared_ignoring_spaces_and_width() -> None:
    assert mailguide.has_intro(
        "ﾃｽﾄ株式会社の 山田　太郎と申します。", "テスト株式会社", "山田 太郎"
    )
    assert mailguide.has_intro("ＡＢＣ社の\n山田です", "ABC社", "山田")
    assert not mailguide.has_intro("テスト株式会社です。山田です。", "テスト株式会社", "山田")


def test_intro_without_a_company_uses_the_name_alone() -> None:
    """会社名（屋号）は任意。なければ名前だけで名乗る。"""
    assert (
        mailguide.self_intro("", "山田 太郎")
        == "名乗り: 「山田 太郎と申します。」と書く（会社名は設定されていないので書かない）。"
    )
    assert mailguide.has_intro("初めてご連絡いたします。山田太郎と申します。", "", "山田 太郎")
    assert not mailguide.has_intro("初めてご連絡いたします。", "", "山田 太郎")


MESSAGING = (
    "# 文面の方針\n## 提供サービス\n- ホームページ制作（公開まで2,000件の素材から選ぶ）\n"
    "## 使える実績\n<!-- 例: 99社 -->\n- 工務店のホームページを12件制作\n- 継続率９０％\n"
    "## 訴求の軸\n- 30社に送る\n"
)


@pytest.mark.parametrize(
    "body",
    [
        "これまで工務店様のサイトを12件制作してまいりました。",
        "これまで１２ 件のお手伝いをしてまいりました。",
        "制作後の継続率は90%です。",
        "2000件の素材から選んで制作します。",
        # 相手のこと
        "1,000棟以上の施工実績を拝見しました。",
        "貴社がこれまでに手がけられた500件の施工事例を拝見しました。",
        "貴社では、年間120件の施工実績があると知りました。",
        "貴社の創業50年の実績に感銘を受けました。",
        "貴社が制作した120件のサイトを拝見いたしました。",
        "貴社の施工事例50件を拝見し、工務店様のサイトを12件制作した経験からご連絡しました。",
        # 実績の文ではない・数ではない
        "資料は5年前のものです。",
        "1社ずつ丁寧に制作しております。1社1社に合わせて制作します。",
        "これまで工務店様のお手伝いをしてまいりました。",
    ],
)
def test_numbers_in_settings_or_about_the_recipient_are_fine(body: str) -> None:
    assert mailguide.check_numbers(body, MESSAGING) == []


@pytest.mark.parametrize(
    ("body", "figure"),
    [
        ("これまで12社のお手伝いをしてまいりました。", "12社"),
        ("これまで、工務店様を中心に\n１２社のサイトを制作してまいりました。", "12社"),
        ("貴社と同じ工務店様のサイトを、12社で制作しました。", "12社"),
        ("貴社のような工務店様12社の実績があります。", "12社"),
        ("貴社の施工事例50件を拝見し、弊社で制作した30件が浮かびました。", "30件"),
        ("・制作実績 2件\n・1,000棟以上", "2件"),
        ("導入いただいた店舗の継続率は９５％です。", "95%"),
        ("これまで1,200社の支援をしました。", "1200社"),
        ("これまで99社を支援しました。", "99社"),  # 説明のコメントの数字は使えない
        ("これまで30社を支援しました。", "30社"),  # ほかの見出しの数字は使えない
        ("これまで2件制作しました。", "2件"),  # 12件 の一部ではない
    ],
)
def test_track_record_numbers_not_in_settings_are_reported(body: str, figure: str) -> None:
    out = mailguide.check_numbers(body, MESSAGING)
    assert len(out) == 1 and f"「{figure}」" in out[0] and "使える実績" in out[0]


def test_known_numbers_of_the_recipient_are_not_reported() -> None:
    body = "館内設計50件の実績に惹かれ、ご連絡しました。"
    assert mailguide.check_numbers(body, MESSAGING)
    assert mailguide.check_numbers(body, MESSAGING, "館内設計を50件手がける") == []
    # 自分たちのことと分かる数字は、相手の調査結果と同じでも知らせる
    assert mailguide.check_numbers("弊社は50件の実績があります。", MESSAGING, "設計50件")


def test_check_reports_numbers_only_when_settings_are_given() -> None:
    assert mailguide.check("制作実績30社のご紹介", GOOD_BODY) == []
    assert any(
        "30社" in a for a in mailguide.check("制作実績30社のご紹介", GOOD_BODY, messaging=MESSAGING)
    )


def _use_results(home: Paths, text: str) -> None:
    path = home.strategy / "messaging.md"
    body = path.read_text(encoding="utf-8")
    path.write_text(body.replace("## 使える実績\n", f"## 使える実績\n- {text}\n"), encoding="utf-8")


def test_put_and_queue_advise_on_numbers_that_differ_from_settings(
    home: Paths, conn: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    from fastapi.testclient import TestClient

    from salesai.web import server

    _use_results(home, "工務店のサイトを12件制作")
    lead = add_lead(conn, 1, memo="累計の施工実績は500件。https://www.company1.example.jp/")
    body = GOOD_BODY + "\nこれまで12社のお手伝いをしてまいりました。500件の施工実績に惹かれました。"
    data = json.dumps({"lead_id": lead["id"], "subject": "改修事例について", "body": body})
    assert cli.main(["--home", str(home.home), "--json", "draft", "put", "--data", data]) == 0
    saved = json.loads(capsys.readouterr().out)["data"]["drafts"][0]
    assert saved["status"] == "draft"  # 保存は止めない
    (advice,) = (a for a in saved["advice"] if "実績の数字" in a)
    assert "「12社」" in advice and "500件" not in advice
    client = TestClient(server.create_app(home, token="t"), base_url="http://127.0.0.1")
    assert "実績の数字「12社」" in client.get("/queue").text
