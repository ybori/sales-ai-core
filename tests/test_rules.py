"""固定ルール R-01〜R-08 の単体テスト（イシュー #7）。分岐網羅率100%を目標にする。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, time, timedelta

import pytest

from salesai import rules

NOW = datetime(2026, 11, 30, 1, 0, tzinfo=UTC)  # 月曜 10:00 JST
SENDER = rules.SenderInfo("山田", "テスト株式会社", "東京都千代田区1-1-1", "03-0000-0000")
WINDOW = rules.SendWindow(time(9, 0), time(18, 0), frozenset(range(5)), "Asia/Tokyo")


def ctx(**over: object) -> rules.SendContext:
    base = rules.SendContext(
        draft_id=1,
        draft_status="approved",
        channel="email",
        lead_eligibility="ok",
        lead_domain="company.example.jp",
        lead_has_business=True,
        recipient="info@company.example.jp",
        recipient_published=True,
        suppressed_emails=frozenset(),
        suppressed_domains=frozenset(),
        sent_domains=frozenset(),
        account_id=1,
        account_address="me@sender.example",
        account_sent_today=0,
        account_daily_cap=50,
        account_warmup_stage=3,
        total_sent_today=0,
        total_daily_cap=100,
        enabled_accounts=10,
        now=NOW,
        window=WINDOW,
        last_sent_at=None,
        min_interval_seconds=120,
        sender=SENDER,
    )
    return replace(base, **over)  # type: ignore[arg-type]


def rules_of(d: rules.Decision) -> set[str]:
    return {r.rule for r in d.reasons}


def test_allowed_returns_clearance_with_footer() -> None:
    d = rules.evaluate(ctx())
    assert d.allowed and d.reasons == ()
    assert d.clearance is not None
    assert d.clearance.recipient == "info@company.example.jp"
    assert "テスト株式会社" in d.clearance.footer
    assert "配信停止" in d.clearance.footer
    assert "配信停止の受付先：me@sender.example" in d.clearance.footer


def test_business_must_be_confirmed() -> None:
    d = rules.evaluate(ctx(lead_has_business=False))
    assert not d.allowed and rules_of(d) == {"R-03"} and "事業内容" in d.reasons[0].message


def test_clearance_cannot_be_forged() -> None:
    with pytest.raises(PermissionError):
        rules.Clearance(draft_id=1, account_id=1, recipient="a@b.jp", footer="x")


@pytest.mark.parametrize(
    "status", ["draft", "rejected", "redo_requested", "sending", "sent", "failed"]
)
def test_t01_unapproved_not_sent(status: str) -> None:
    d = rules.evaluate(ctx(draft_status=status))
    assert not d.allowed and "R-01" in rules_of(d)


def test_t02_suppressed_email_and_domain() -> None:
    d = rules.evaluate(ctx(suppressed_emails=frozenset({"info@company.example.jp"})))
    assert not d.allowed and "R-02" in rules_of(d)
    d = rules.evaluate(ctx(suppressed_domains=frozenset({"company.example.jp"})))
    assert not d.allowed and "R-02" in rules_of(d)
    # 宛先のドメインとリードのドメインが違っても、どちらかが停止なら送らない
    d = rules.evaluate(
        ctx(
            recipient="sales@other.example.jp", suppressed_domains=frozenset({"company.example.jp"})
        )
    )
    assert "R-02" in rules_of(d)
    # 大文字小文字の違いは同じとみなす
    d = rules.evaluate(
        ctx(
            recipient="INFO@Company.Example.JP",
            suppressed_emails=frozenset({"info@company.example.jp"}),
        )
    )
    assert "R-02" in rules_of(d)


@pytest.mark.parametrize("elig", ["no_solicit", "captcha", "no_contact", "excluded"])
def test_t06_not_eligible(elig: str) -> None:
    d = rules.evaluate(ctx(lead_eligibility=elig))
    assert not d.allowed and "R-03" in rules_of(d)


@pytest.mark.parametrize("recipient", [None, "", "not-an-email"])
def test_email_requires_valid_recipient(recipient: str | None) -> None:
    d = rules.evaluate(ctx(recipient=recipient))
    assert not d.allowed and "R-03" in rules_of(d)


def test_email_must_be_published_by_the_recipient() -> None:
    """公表されている事業用アドレスだけに送る（2026-11-27 決定）。"""
    d = rules.evaluate(ctx(recipient_published=False))
    assert not d.allowed and rules_of(d) == {"R-03"}
    assert "公表" in d.reasons[0].message


FORM = rules.FormFacts(
    form_url="https://company.example.jp/contact",
    has_map=True,
    captcha=False,
    body_length=300,
    char_limit=500,
    sent_today=0,
    daily_cap=20,
)


def fctx(**over: object) -> rules.SendContext:
    form = replace(FORM, **{k: v for k, v in over.items() if k in FORM.__dataclass_fields__})
    rest = {k: v for k, v in over.items() if k not in FORM.__dataclass_fields__}
    base = {
        "channel": "form",
        "recipient": None,
        "recipient_published": False,
        "account_id": None,
        "account_address": None,
        "form": form,
    }
    return ctx(**{**base, **rest})


def test_form_channel_does_not_need_email_or_account() -> None:
    d = rules.evaluate(fctx())
    assert d.allowed and d.clearance is not None
    assert d.clearance.channel == "form" and d.clearance.account_id is None
    assert d.clearance.recipient == "https://company.example.jp/contact"
    assert "テスト株式会社" in d.clearance.footer and "お知らせください" in d.clearance.footer


def test_t09_form_with_captcha_is_not_sent() -> None:
    d = rules.evaluate(fctx(captcha=True))
    assert not d.allowed and rules_of(d) == {"R-09"} and "CAPTCHA" in d.reasons[0].message


def test_t16_form_text_over_limit_is_not_sent() -> None:
    d = rules.evaluate(fctx(body_length=501))
    assert not d.allowed and rules_of(d) == {"R-09"}
    assert rules.evaluate(fctx(body_length=500)).allowed
    assert rules.evaluate(fctx(char_limit=None, body_length=5000)).allowed


def test_form_needs_map_and_url() -> None:
    d = rules.evaluate(fctx(has_map=False))
    assert rules_of(d) == {"R-09"}
    d = rules.evaluate(fctx(form_url=None))
    assert "R-03" in rules_of(d)
    d = rules.evaluate(fctx(form=None))
    assert {"R-03", "R-04"} <= rules_of(d)


def test_form_daily_cap() -> None:
    d = rules.evaluate(fctx(sent_today=20))
    assert rules_of(d) == {"R-04"}
    d = rules.evaluate(fctx(daily_cap=999, sent_today=rules.HARD_MAX_FORMS_PER_DAY))
    assert rules_of(d) == {"R-04"}  # 設定でコード上の最大値を超えられない
    assert rules.effective_form_cap(-1) == 0
    assert rules.effective_form_cap(5) == 5


def test_no_solicit_form_is_not_sent() -> None:
    d = rules.evaluate(fctx(lead_eligibility="no_solicit"))
    assert not d.allowed and "R-03" in rules_of(d)


def test_email_needs_sender_address() -> None:
    d = rules.evaluate(ctx(account_address=None))
    assert not d.allowed and rules_of(d) == {"R-04"}


def test_t06_second_mail_to_same_domain() -> None:
    d = rules.evaluate(ctx(sent_domains=frozenset({"company.example.jp"})))
    assert not d.allowed and rules_of(d) == {"R-07"}


def test_t03_account_cap_reached() -> None:
    d = rules.evaluate(ctx(account_sent_today=50))
    assert not d.allowed and rules_of(d) == {"R-04"}
    assert rules.evaluate(ctx(account_sent_today=49)).allowed


def test_t03_total_cap_reached() -> None:
    d = rules.evaluate(ctx(total_sent_today=100))
    assert not d.allowed and rules_of(d) == {"R-04"}


def test_t03_no_account_available() -> None:
    d = rules.evaluate(ctx(account_id=None, account_address=None))
    assert not d.allowed and "R-04" in rules_of(d)


def test_t03_settings_cannot_exceed_hard_max() -> None:
    # DB を直接書き換えて上限を上げても、実効値はコード上の最大値で止まる
    d = rules.evaluate(ctx(account_daily_cap=10_000, account_sent_today=rules.HARD_MAX_PER_ACCOUNT))
    assert "R-04" in rules_of(d)
    d = rules.evaluate(
        ctx(total_daily_cap=10_000, enabled_accounts=100, total_sent_today=rules.HARD_MAX_TOTAL)
    )
    assert "R-04" in rules_of(d)


def test_t03_total_cap_is_linked_to_account_count() -> None:
    """全体の上限は「有効なアドレス数 × 50通」。アドレスを増やせば上がるが、天井は超えない。"""
    assert rules.effective_total_cap(10_000, 1) == rules.HARD_MAX_PER_ACCOUNT
    assert rules.effective_total_cap(10_000, 3) == 3 * rules.HARD_MAX_PER_ACCOUNT
    assert rules.effective_total_cap(10_000, 100) == rules.HARD_MAX_TOTAL
    assert rules.effective_total_cap(10_000, 0) == 0
    assert rules.effective_total_cap(10_000, -1) == 0
    d = rules.evaluate(
        ctx(total_daily_cap=10_000, enabled_accounts=2, total_sent_today=100, account_sent_today=0)
    )
    assert "R-04" in rules_of(d)
    # 月1万件（平日22日）に届く天井がある
    assert rules.HARD_MAX_TOTAL * 22 >= 10_000


def test_warmup_caps() -> None:
    assert rules.effective_account_cap(50, 0) == 10
    assert rules.effective_account_cap(50, 1) == 20
    assert rules.effective_account_cap(5, 3) == 5
    assert rules.effective_account_cap(50, 99) == rules.HARD_MAX_PER_ACCOUNT
    assert rules.effective_account_cap(50, -1) == 10
    assert rules.effective_account_cap(-5, 3) == 0
    d = rules.evaluate(ctx(account_warmup_stage=0, account_sent_today=10))
    assert "R-04" in rules_of(d)
    assert rules.warmup_stage_for_age(0) == 0
    assert rules.warmup_stage_for_age(7) == 1
    assert rules.warmup_stage_for_age(100) == len(rules.WARMUP_CAPS) - 1
    assert rules.warmup_stage_for_age(-3) == 0


def test_effective_total_and_interval() -> None:
    assert rules.effective_total_cap(-1, 10) == 0
    assert rules.effective_total_cap(10, 10) == 10
    assert rules.effective_min_interval(1) == rules.HARD_MIN_INTERVAL_SECONDS
    assert rules.effective_min_interval(600) == 600


@pytest.mark.parametrize(
    "now",
    [
        datetime(2026, 11, 29, 1, 0, tzinfo=UTC),  # 日曜 10:00 JST
        datetime(2026, 11, 29, 23, 59, tzinfo=UTC),  # 月曜 08:59 JST
        datetime(2026, 11, 30, 9, 0, tzinfo=UTC),  # 月曜 18:00 JST（終了時刻は含まない）
    ],
)
def test_t17_outside_window(now: datetime) -> None:
    d = rules.evaluate(ctx(now=now))
    assert not d.allowed and rules_of(d) == {"R-05"}


def test_t17_window_start_is_inclusive() -> None:
    assert rules.evaluate(ctx(now=datetime(2026, 11, 30, 0, 0, tzinfo=UTC))).allowed


def test_t17_interval_below_minimum() -> None:
    d = rules.evaluate(ctx(last_sent_at=NOW - timedelta(seconds=119)))
    assert not d.allowed and rules_of(d) == {"R-08"}
    assert rules.evaluate(ctx(last_sent_at=NOW - timedelta(seconds=120))).allowed
    # 設定で下限より短くしても、コード上の下限は守られる
    d = rules.evaluate(ctx(min_interval_seconds=1, last_sent_at=NOW - timedelta(seconds=30)))
    assert "R-08" in rules_of(d)


def test_t05_sender_info_missing() -> None:
    d = rules.evaluate(ctx(sender=None))
    assert not d.allowed and rules_of(d) == {"R-06"}
    d = rules.evaluate(ctx(sender=replace(SENDER, address=" ")))
    assert not d.allowed and rules_of(d) == {"R-06"}


def test_all_reasons_are_reported_together() -> None:
    d = rules.evaluate(ctx(draft_status="draft", lead_eligibility="no_solicit", sender=None))
    assert {"R-01", "R-03", "R-06"} <= rules_of(d)


def test_helpers() -> None:
    assert rules.email_domain("A@Example.COM ") == "example.com"
    assert rules.is_valid_email("a@b.jp")
    assert not rules.is_valid_email("a@b")


def test_r07_shared_mail_domains_are_judged_per_address() -> None:
    """Gmail などの共有のドメインは、ドメインではなくアドレスで「同じ相手」を判定する。"""
    assert rules.recipient_key("Info@Company.example.jp") == "company.example.jp"
    assert rules.recipient_key(" Shop.A@Gmail.com ") == "shop.a@gmail.com"
    assert rules.recipient_key("taro@abc.so-net.ne.jp") == "taro@abc.so-net.ne.jp"  # サブドメイン
    assert rules.is_shared_mail_domain("docomo.ne.jp")
    assert not rules.is_shared_mail_domain("notgmail.com")
    gmail = dict(lead_domain="shop-b.example.jp", recipient="shop.b@gmail.com")
    # 別の事業者が gmail.com に送信済みでも、送れる
    d = rules.evaluate(ctx(**gmail, sent_domains=frozenset({"shop.a@gmail.com"})))
    assert d.allowed
    # 同じアドレスには送らない
    d = rules.evaluate(ctx(**gmail, sent_domains=frozenset({"shop.b@gmail.com"})))
    assert not d.allowed and rules_of(d) == {"R-07"}
    # 同じ事業者（サイトのドメイン）に送っていれば、アドレスが違っても送らない
    d = rules.evaluate(ctx(**gmail, sent_domains=frozenset({"shop-b.example.jp"})))
    assert not d.allowed and rules_of(d) == {"R-07"}


@pytest.mark.parametrize(
    ("address", "contact", "expected"),
    [
        ("東京都千代田区丸の内1-2-3", "03-1234-5678", []),
        ("東京都千代田区丸の内1-2-3", "info@example.jp", []),
        ("東京都千代田区丸の内1-2-3", "https://example.jp/contact", []),
        ("東京都千代田区丸の内1-2-3", "(03)1234-5678", []),
        ("千葉県", "03-1234-5678", ["住所は番地まで"]),
        ("東京都千代田区丸の内1-2-3", "000", ["連絡先には"]),
        ("", "", ["住所が空", "連絡先が空"]),
    ],
)
def test_sender_info_must_be_enough_for_the_legal_display(
    address: str, contact: str, expected: list[str]
) -> None:
    """特定電子メール法の表示（住所・苦情や問い合わせの受付先）に足りるかを確かめる。"""
    s = rules.SenderInfo("山田", "テスト株式会社", address, contact)
    problems = rules.sender_problems(s)
    assert len(problems) == len(expected)
    for want, got in zip(expected, problems, strict=True):
        assert want in got
    assert s.is_complete() is (not expected)
    if expected:
        d = rules.evaluate(ctx(sender=s))
        assert not d.allowed and rules_of(d) == {"R-06"}
    assert rules.sender_problems(rules.SenderInfo("", "", "1-2-3丁目", "03-1234-5678")) == [
        "送信者名が空です",
    ]


def test_company_is_optional_and_leaves_no_blank_line() -> None:
    """法律が求めるのは「氏名または名称」。会社名（屋号）がなくても、名前があれば送れる。"""
    s = rules.SenderInfo("山田 太郎", "", "東京都千代田区丸の内1-2-3", "03-1234-5678")
    assert rules.sender_problems(s) == [] and s.is_complete()
    assert rules.evaluate(ctx(sender=s)).allowed
    assert rules.signature_lines(s)[0] == "山田 太郎"
    assert "" not in rules.signature_lines(s)
    assert "\n山田 太郎\n東京都千代田区" in rules.build_footer(s, "me@sender.example")
    form = rules.build_form_footer(s)
    assert form.startswith("\n\n山田 太郎\n東京都千代田区")


def test_footer_shows_basis_and_inquiry_contact() -> None:
    footer = rules.build_footer(SENDER, "me@sender.example")
    assert "03-0000-0000" in footer and rules.BASIS_NOTE in footer
    assert SENDER.address in footer and SENDER.contact in rules.build_form_footer(SENDER)


def test_self_test_clearance() -> None:
    ok = rules.clear_self_test(1, "me@sender.example", SENDER, 0)
    assert ok.allowed and ok.clearance is not None
    assert ok.clearance.recipient == "me@sender.example" and ok.clearance.draft_id == 0
    assert ok.clearance.footer == rules.build_footer(SENDER, "me@sender.example")
    over = rules.clear_self_test(1, "me@sender.example", SENDER, rules.SELF_TEST_MAX_PER_DAY)
    assert [r.rule for r in over.reasons] == ["R-04"] and over.clearance is None
    # 自分宛てのテストなので、送信者情報が空でも送れる（入っている分だけフッターに載る）
    empty = rules.SenderInfo("", "", "", "")
    blank = rules.clear_self_test(1, "a@b.jp", empty, 0)
    assert blank.allowed and blank.clearance is not None
    assert rules.OPTOUT_LABEL in blank.clearance.footer


def test_signature_follows_japanese_order_and_keeps_legal_lines() -> None:
    """署名は日本の順（会社名 → 部署・役職と名前 → 住所 → 連絡先 → サイト → その他）。

    選んだ線で囲み、法定の案内はその下に置く。
    """
    sender = rules.SenderInfo(
        "山田 太郎",
        "テスト株式会社",
        "東京都千代田区1-1-1",
        "03-0000-0000",
        "営業時間 平日 9:00〜18:00\n\n",
        title="営業部 部長",
        url="https://x.jp/",
    )
    footer = rules.build_footer(sender, "me@sender.example")
    line = rules.LINE_STYLES["thin"][1]
    assert footer == (
        f"\n\n{line}\n"
        "テスト株式会社\n"
        "営業部 部長\u3000山田 太郎\n"  # 役職は名前の前
        "東京都千代田区1-1-1\n"
        "TEL: 03-0000-0000\n"
        "HP: https://x.jp/\n"
        "営業時間 平日 9:00〜18:00\n"  # 空行は詰める
        f"{line}\n"
        f"{rules.BASIS_NOTE}\n{rules.UNSUBSCRIBE_INSTRUCTION}\n"
        f"{rules.OPTOUT_LABEL}me@sender.example\n"
    )
    # フォームは線を付けず、会社名と部署・役職と名前を1行に
    form = rules.build_form_footer(sender)
    assert form.startswith("\n\nテスト株式会社 営業部 部長 山田 太郎\n東京都千代田区1-1-1\n")
    assert line not in form and rules.FORM_OPTOUT in form
    assert rules.signature_problem("a\nb\nc\nd\ne") is None
    assert "5 行" in (rules.signature_problem("a\nb\nc\nd\ne\nf") or "")
    assert "200 文字" in (rules.signature_problem("x" * 201) or "")


@pytest.mark.parametrize("style", list(rules.LINE_STYLES))
def test_every_line_style_keeps_the_legal_lines(style: str) -> None:
    from dataclasses import replace

    sender = replace(SENDER, line=style, line_custom="◆━━━━◆")
    footer = rules.build_footer(sender, "me@sender.example")
    for must in (SENDER.company, SENDER.name, SENDER.address, SENDER.contact, rules.BASIS_NOTE):
        assert must in footer
    assert footer.endswith(f"{rules.OPTOUT_LABEL}me@sender.example\n")
    if style == "none":
        assert f"{SENDER.contact}\n\n{rules.BASIS_NOTE}" in footer  # 線なしは空行で区切る
    elif style == "custom":
        assert footer.count("◆━━━━◆") == 2
    else:
        assert footer.count(rules.LINE_STYLES[style][1]) == 2


def test_signature_field_checks() -> None:
    assert rules.one_line_problem("営業部 部長", "部署・役職", rules.TITLE_MAX) is None
    assert "1行" in (rules.one_line_problem("a\nb", "部署・役職", rules.TITLE_MAX) or "")
    assert "40 文字" in (rules.one_line_problem("x" * 41, "部署・役職", rules.TITLE_MAX) or "")
    assert rules.url_problem("") is None and rules.url_problem("https://x.jp/") is None
    assert rules.url_problem("x.jp") and rules.url_problem("https://x.jp/ y")
    assert rules.line_custom_problem("◆━━━◆") is None
    assert rules.line_custom_problem("https://evil.example/") and rules.line_custom_problem(
        "a@b.jp"
    )
    assert "1行" in (rules.line_custom_problem("━━\n━━") or "")
    long_url = "https://x.jp/" + "a" * rules.URL_MAX
    assert f"{rules.URL_MAX} 文字" in (rules.url_problem(long_url) or "")
    # 空の「自分で入れる」や知らない形は、細い線にする
    from dataclasses import replace

    thin = rules.LINE_STYLES["thin"][1]
    assert rules.signature_line(replace(SENDER, line="custom")) == thin
    assert rules.signature_line(replace(SENDER, line="??")) == thin


@pytest.mark.parametrize(
    ("sent", "bounced", "verdict"),
    [
        (0, 0, "ok"),
        (20, 1, "ok"),  # 送った数が少ないうちは、1通で注意にしない
        (20, 2, "warn"),
        (100, 2, "ok"),
        (100, 3, "warn"),
        (40, 3, "stop"),
        (100, 5, "stop"),
    ],
)
def test_bounce_verdict(sent: int, bounced: int, verdict: str) -> None:
    """届かなかった割合のしきい値（#6）：割合と数の両方を満たしたときだけ、注意・停止にする。"""
    assert rules.bounce_verdict(sent, bounced) == verdict


@pytest.mark.parametrize(
    ("contact", "lines"),
    [
        ("03-0000-0000 / info@example.jp", ["TEL: 03-0000-0000", "Mail: info@example.jp"]),
        ("TEL 03-0000-0000／Mail：info@example.jp", ["TEL: 03-0000-0000", "Mail: info@example.jp"]),
        ("電話：03-0000-0000\ne-mail: a@b.jp", ["TEL: 03-0000-0000", "Mail: a@b.jp"]),
        ("03-0000-0000 info@example.jp", ["TEL: 03-0000-0000", "Mail: info@example.jp"]),
        ("info@example.jp", ["Mail: info@example.jp"]),
        ("03-0000-0000", ["TEL: 03-0000-0000"]),
        ("FAX 03-0000-0001", ["FAX 03-0000-0001"]),  # 見分けられないものは、書いたまま
        ("平日 9〜17時 a@b.jp", ["平日 9〜17時 a@b.jp"]),
        ("https://example.jp/contact", ["https://example.jp/contact"]),
        ("（連絡先）", ["（連絡先）"]),
    ],
)
def test_contact_is_labelled(contact: str, lines: list[str]) -> None:
    """署名の連絡先：電話に TEL:、メールに Mail: を付ける。書いた内容は落とさない。"""
    assert rules.contact_lines(contact) == lines
