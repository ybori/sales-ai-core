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
