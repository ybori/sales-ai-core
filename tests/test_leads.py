"""リードのコマンド（イシュー #12）。T-13。"""

from __future__ import annotations

import sqlite3

import pytest

from salesai import leads
from salesai.errors import NotFoundError, ValidationError
from tests.conftest import add_approved_draft, add_lead


def test_t13_same_domain_is_merged(conn: sqlite3.Connection) -> None:
    a = add_lead(conn, 1, email=None, form_url="https://company1.example.jp/contact")
    b = leads.add_lead(
        conn,
        leads.parse_input(
            {
                "company": "株式会社テスト1（別表記）",
                "url": "http://company1.example.jp/recruit",
                "source_url": "https://search.example/1",
                "email": "info@company1.example.jp",
                "email_source_url": "https://company1.example.jp/contact",
            }
        ),
    )
    assert a["id"] == b["id"] and b["duplicate"] and not a["duplicate"]
    assert conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 1
    assert b["email"] == "info@company1.example.jp"  # 空いていた項目は補う
    assert b["company"] == "株式会社テスト1"  # 既存の値は上書きしない


def test_normalize_domain() -> None:
    assert leads.normalize_domain("https://WWW.Example.co.jp/path") == "example.co.jp"
    assert leads.normalize_domain("example.jp") == "example.jp"


def test_validation_errors_have_hints() -> None:
    with pytest.raises(ValidationError) as e:
        leads.parse_input({"company": "", "url": "ftp://x", "email": "bad", "foo": 1})
    hint = e.value.hint
    assert "company" in hint and "source_url" in hint and "email" in hint and "foo" in hint
    with pytest.raises(ValidationError):
        leads.parse_input(["not", "object"])
    with pytest.raises(ValidationError):
        leads.parse_input(
            {
                "company": "a",
                "url": "https://a.jp",
                "source_url": "https://a.jp",
                "memo": "x" * (leads.MAX_MEMO + 1),
            }
        )


@pytest.mark.parametrize(
    "text",
    [
        "営業目的のご連絡はご遠慮ください",
        "セールスお断り",
        "当社への営業メールは固くお断りいたします",
        "勧誘はお断りします",
        "営業のお電話はお断りしております",
    ],
)
def test_no_solicit_detected(conn: sqlite3.Connection, text: str) -> None:
    lead = add_lead(conn, 1, no_solicit_text=text)
    assert lead["eligibility"] == "no_solicit"
    assert lead["eligibility_evidence"]


def test_no_solicit_detected_in_memo_even_if_ai_missed(conn: sqlite3.Connection) -> None:
    lead = add_lead(
        conn, 1, memo="問い合わせページに「営業目的のお問い合わせはご遠慮ください」とある"
    )
    assert lead["eligibility"] == "no_solicit"
    assert "ご遠慮" in lead["eligibility_evidence"]


@pytest.mark.parametrize(
    "memo",
    [
        "問い合わせページ上に営業お断り表記は確認されなかった。",
        "営業お断りの表記なし。公開アドレスあり",
        "営業お断り：なし",
        "営業お断り表示の有無：なし",
        "営業目的のご連絡はご遠慮くださいといった記載は見当たらない",
    ],
)
def test_memo_saying_there_is_no_refusal_is_not_no_solicit(
    conn: sqlite3.Connection, memo: str
) -> None:
    assert add_lead(conn, 1, memo=memo)["eligibility"] == "ok"


def test_negation_in_one_sentence_does_not_hide_another(conn: sqlite3.Connection) -> None:
    lead = add_lead(
        conn, 1, memo="営業お断り表示の有無：なし。ただしフッターに「セールスはお断りします」"
    )
    assert lead["eligibility"] == "no_solicit"
    assert "セールス" in lead["eligibility_evidence"]


def _misjudge(conn: sqlite3.Connection, lead_id: int, evidence: str) -> None:
    """以前の検出ルールで誤って「営業お断り」にされた状態を作る。"""
    conn.execute(
        "UPDATE leads SET eligibility = 'no_solicit', eligibility_evidence = ? WHERE id = ?",
        (evidence, lead_id),
    )


def test_recheck_restores_misjudged_lead(conn: sqlite3.Connection) -> None:
    memo = "問い合わせページ上に営業お断り表記は確認されなかった。"
    lead = add_lead(conn, 1, memo=memo)
    _misjudge(conn, int(lead["id"]), memo)
    out = leads.recheck_no_solicit(conn, int(lead["id"]))
    assert out["rechecked"] == "restored" and out["eligibility"] == "ok"
    assert out["eligibility_evidence"] == ""
    action = conn.execute("SELECT action FROM audit_log ORDER BY id DESC").fetchone()[0]
    assert action == "lead.recheck"
    # 連絡先がなければ no_contact に戻す
    other = add_lead(conn, 2, email=None, form_url=None, memo=memo)
    _misjudge(conn, int(other["id"]), memo)
    assert leads.recheck_no_solicit(conn, int(other["id"]))["eligibility"] == "no_contact"


def test_recheck_keeps_real_refusal(conn: sqlite3.Connection) -> None:
    lead = add_lead(conn, 1, no_solicit_text="営業のお電話はお断りしております")
    out = leads.recheck_no_solicit(conn, int(lead["id"]))
    assert out["rechecked"] == "kept" and out["eligibility"] == "no_solicit"
    ok = add_lead(conn, 2)
    assert leads.recheck_no_solicit(conn, int(ok["id"]))["rechecked"] == "skipped"


def test_recheck_rereads_the_email_page(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    from salesai import pagecheck

    lead = add_lead(conn, 1)
    _misjudge(conn, int(lead["id"]), "営業お断りの表記なし")
    monkeypatch.setattr(
        pagecheck,
        "check",
        lambda url, email, fetcher=None: pagecheck.PageCheck(True, refusal="営業メールお断り"),
    )
    out = leads.recheck_no_solicit(conn, int(lead["id"]))
    assert out["rechecked"] == "kept" and "営業メールお断り" in out["reason"]
    monkeypatch.setattr(
        pagecheck,
        "check",
        lambda url, email, fetcher=None: pagecheck.PageCheck(False, reason="読めません"),
    )
    assert leads.recheck_no_solicit(conn, int(lead["id"]))["rechecked"] == "kept"


def test_no_contact_and_captcha(conn: sqlite3.Connection) -> None:
    assert add_lead(conn, 1, email=None)["eligibility"] == "no_contact"
    lead = add_lead(conn, 2, email=None, form_url="https://company2.example.jp/f", captcha=True)
    assert lead["eligibility"] == "captcha"
    assert add_lead(conn, 3)["eligibility"] == "ok"


def test_ineligible_is_not_reset_by_later_add(conn: sqlite3.Connection) -> None:
    add_lead(conn, 1, no_solicit_text="営業お断り")
    again = add_lead(conn, 1)
    assert again["eligibility"] == "no_solicit"
    ok = add_lead(conn, 2)
    worse = add_lead(conn, 2, no_solicit_text="営業お断り")
    assert ok["id"] == worse["id"] and worse["eligibility"] == "no_solicit"
    add_lead(conn, 3, email=None)
    assert add_lead(conn, 3)["eligibility"] == "ok"  # 連絡先が見つかれば ok にできる


def test_list_filters(conn: sqlite3.Connection) -> None:
    add_lead(conn, 1)
    add_lead(conn, 2, industry="小売業", region="大阪府")
    add_lead(conn, 3, no_solicit_text="営業お断り")
    add_approved_draft(conn, 4)
    assert [x["id"] for x in leads.list_leads(conn, eligibility="ok")] == [1, 2, 4]
    assert [x["id"] for x in leads.list_leads(conn, industry="小売")] == [2]
    assert [x["id"] for x in leads.list_leads(conn, region="大阪")] == [2]
    assert [x["id"] for x in leads.list_leads(conn, query="company3")] == [3]
    assert [x["id"] for x in leads.list_leads(conn, eligibility="ok", without_draft=True)] == [1, 2]
    assert len(leads.list_leads(conn, limit=1, offset=1)) == 1
    with pytest.raises(ValidationError):
        leads.list_leads(conn, eligibility="bad")


def test_exclude(conn: sqlite3.Connection) -> None:
    lead = add_lead(conn, 1)
    out = leads.exclude_lead(conn, lead["id"], "競合のため")
    assert out["eligibility"] == "excluded" and out["eligibility_evidence"] == "競合のため"
    with pytest.raises(NotFoundError):
        leads.exclude_lead(conn, 999, "")


# ---- クライアント仕様書 v3.0 の項目 -----------------------------------------------------


def test_spec_fields_are_saved_and_unknown_stays_null(conn: sqlite3.Connection) -> None:
    lead = add_lead(
        conn,
        1,
        category="A",
        owner_name="山田 花子",
        business="トレーナー養成スクール",
        instagram_url="https://instagram.com/Yamada_Trainer/reels/",
        revenue="未確認",
        employees="不明",
        stores="3店舗",
        other_sns=["https://x.com/y", "https://youtube.com/@y"],
        fit_score=82,
        fit_reason="業種: 30（養成スクール）",
        similarity_score=70,
        similarity_reason="養成講座と開業支援",
        evidence_urls=["https://company1.example.jp/about"],
        verified=True,
    )
    assert lead["category"] == "school" and lead["owner_name"] == "山田 花子"
    assert lead["instagram_url"] == "https://www.instagram.com/yamada_trainer/"
    assert lead["revenue"] is None and lead["employees"] is None  # 推測で埋めない
    assert lead["stores"] == "3店舗" and "youtube" in lead["other_sns"]
    assert (lead["fit_score"], lead["similarity_score"], lead["verified"]) == (82, 70, 1)


@pytest.mark.parametrize(
    ("over", "message"),
    [
        ({"fit_score": 80}, "fit_reason"),
        ({"fit_score": 101, "fit_reason": "x"}, "0〜100"),
        ({"similarity_score": "高い", "similarity_reason": "x"}, "0〜100"),
        ({"category": "Z"}, "category"),
        ({"instagram_url": "https://www.instagram.com/p/abc/"}, "プロフィール"),
        ({"evidence_urls": ["not a url"]}, "evidence_urls"),
        ({"evidence_urls": 3}, "evidence_urls"),
        ({"source": "tiktok"}, "source"),
    ],
)
def test_spec_field_validation(over: dict[str, object], message: str) -> None:
    base: dict[str, object] = {
        "company": "a",
        "url": "https://a.example.jp",
        "source_url": "https://a.example.jp",
    }
    with pytest.raises(ValidationError) as e:
        leads.parse_input({**base, **over})
    assert message in e.value.hint


def test_instagram_only_lead_and_merge_with_website(conn: sqlite3.Connection) -> None:
    """Instagram だけの候補と、公式サイトのある事業者が同じなら1件にまとめる。"""
    insta = leads.add_lead(
        conn,
        leads.parse_input(
            {
                "company": "ヨガ講師 Aさん",
                "url": "https://www.instagram.com/yoga_a/",
                "source_url": "https://www.instagram.com/yoga_a/",
                "source": "instagram",
                "similarity_score": 75,
                "similarity_reason": "養成講座",
            }
        ),
    )
    assert insta["domain"] == "instagram.com/yoga_a" and insta["eligibility"] == "no_contact"
    assert insta["instagram_url"] == "https://www.instagram.com/yoga_a/"
    other = leads.add_lead(
        conn,
        leads.parse_input(
            {
                "company": "ヨガ講師 Bさん",
                "url": "https://www.instagram.com/yoga_b/",
                "source_url": "https://www.instagram.com/yoga_b/",
            }
        ),
    )
    assert other["id"] != insta["id"]  # Instagram 同士はドメインが同じでも別の事業者
    site = leads.add_lead(
        conn,
        leads.parse_input(
            {
                "company": "Aヨガスタジオ",
                "url": "https://a-yoga.example.jp",
                "source_url": "https://a-yoga.example.jp",
                "email": "info@a-yoga.example.jp",
                "email_source_url": "https://a-yoga.example.jp/contact",
                "instagram_url": "https://instagram.com/yoga_a",
                "evidence_urls": ["https://a-yoga.example.jp"],
            }
        ),
    )
    assert site["id"] == insta["id"] and site["duplicate"]
    assert site["eligibility"] == "ok" and site["email"] == "info@a-yoga.example.jp"


def test_merge_overwrites_scores_and_unions_evidence(conn: sqlite3.Connection) -> None:
    add_lead(conn, 1, fit_score=40, fit_reason="初回", evidence_urls=["https://a.example.jp/1"])
    out = add_lead(
        conn,
        1,
        category="content",
        fit_score=75,
        fit_reason="再評価",
        verified=True,
        evidence_urls=["https://a.example.jp/1", "https://a.example.jp/2"],
    )
    assert (out["fit_score"], out["fit_reason"], out["category"], out["verified"]) == (
        75,
        "再評価",
        "content",
        1,
    )
    assert out["evidence_urls"].split("\n") == ["https://a.example.jp/1", "https://a.example.jp/2"]


def test_update_lead(conn: sqlite3.Connection) -> None:
    lead = add_lead(conn, 1, email=None)
    assert lead["eligibility"] == "no_contact"
    out = leads.update_lead(
        conn,
        int(lead["id"]),
        {
            "form_url": "https://company1.example.jp/contact",
            "fit_score": 60,
            "fit_reason": "x",
            "revenue": "年商8,000万円（会社概要）",
            "evidence_urls": ["https://company1.example.jp/c"],
            "verified": True,
            "business": None,
        },
    )
    assert out["eligibility"] == "ok" and out["revenue"].startswith("年商") and out["verified"] == 1
    out = leads.update_lead(conn, int(lead["id"]), {"no_solicit_text": "営業お断り"})
    assert out["eligibility"] == "no_solicit"
    assert leads.update_lead(conn, int(lead["id"]), {}) == leads.get_lead(conn, int(lead["id"]))
    with pytest.raises(ValidationError):
        leads.update_lead(conn, int(lead["id"]), {"company": "別名"})
    with pytest.raises(ValidationError):
        leads.update_lead(conn, int(lead["id"]), {"fit_score": 50})
    with pytest.raises(ValidationError):
        leads.update_lead(conn, int(lead["id"]), "x")
    with pytest.raises(NotFoundError):
        leads.update_lead(conn, 999, {})


def test_client_eval_and_deal(conn: sqlite3.Connection) -> None:
    lead = add_lead(conn, 1)
    out = leads.set_client_eval(conn, int(lead["id"]), "条件次第", "年商を確認したい")
    assert out["client_eval"] == "conditional" and out["client_eval_note"] == "年商を確認したい"
    assert out["eligibility"] == "ok"  # 評価で送信可否は変えない
    assert leads.set_client_eval(conn, int(lead["id"]), "営業対象外")["client_eval"] == "no"
    assert leads.set_client_eval(conn, int(lead["id"]), None)["client_eval"] is None
    with pytest.raises(ValidationError):
        leads.set_client_eval(conn, int(lead["id"]), "たぶん")
    d = leads.set_deal(conn, int(lead["id"]), "meeting_set", "12/5 14時 Zoom", "社長と")
    assert (d["deal_status"], d["next_action"], d["deal_note"]) == (
        "meeting_set",
        "12/5 14時 Zoom",
        "社長と",
    )
    d = leads.set_deal(conn, int(lead["id"]), "won")
    assert d["next_action"] == "12/5 14時 Zoom"  # 渡さなければ残す
    with pytest.raises(ValidationError):
        leads.set_deal(conn, int(lead["id"]), "maybe")


def test_list_by_spec_filters(conn: sqlite3.Connection) -> None:
    add_lead(conn, 1, category="A", fit_score=50, fit_reason="x")
    add_lead(conn, 2, category="B", fit_score=90, fit_reason="x", source="instagram")
    add_lead(conn, 3, category="A")
    leads.set_client_eval(conn, 1, "want")
    assert [x["id"] for x in leads.list_leads(conn, category="A")] == [1, 3]
    assert [x["id"] for x in leads.list_leads(conn, category="school")] == [1, 3]
    assert [x["id"] for x in leads.list_leads(conn, sort="score")] == [2, 1, 3]
    assert [x["id"] for x in leads.list_leads(conn, min_score=60)] == [2]
    assert [x["id"] for x in leads.list_leads(conn, unscored=True)] == [3]
    assert [x["id"] for x in leads.list_leads(conn, source="instagram")] == [2]
    assert [x["id"] for x in leads.list_leads(conn, client_eval="want")] == [1]
    assert [x["id"] for x in leads.list_leads(conn, client_eval="none")] == [2, 3]
    assert [x["id"] for x in leads.list_leads(conn, sort="similarity")] == [1, 2, 3]
    for bad in ({"category": "Z"}, {"client_eval": "x"}, {"sort": "name"}):
        with pytest.raises(ValidationError):
            leads.list_leads(conn, **bad)  # type: ignore[arg-type]


# ---- 公表されている事業用アドレスだけに送る（2026-11-27 決定） ------------------------------


def _obj(**over: object) -> dict[str, object]:
    base: dict[str, object] = {
        "company": "株式会社A",
        "url": "https://www.a.example.jp/",
        "source_url": "https://www.a.example.jp/about",
        "email": "info@a.example.jp",
        "email_source_url": "https://www.a.example.jp/contact",
    }
    base.update(over)
    return base


def test_email_requires_the_page_where_it_was_published() -> None:
    with pytest.raises(ValidationError) as e:
        leads.parse_input(_obj(email_source_url=None))
    assert "email_source_url" in e.value.hint
    assert leads.parse_input(_obj()).email_source_url == "https://www.a.example.jp/contact"
    # メールがなければ掲載ページは持たない
    assert leads.parse_input(_obj(email=None)).email_source_url is None


@pytest.mark.parametrize(
    "page",
    [
        "https://www.a.example.jp/contact",
        "https://a.example.jp/company/",
        "https://shop.a.example.jp/info",
        "https://www.instagram.com/a_official/",
        "https://www.youtube.com/@a_official/about",
    ],
)
def test_own_site_or_own_sns_is_accepted(page: str) -> None:
    lead = leads.parse_input(
        _obj(
            email_source_url=page,
            instagram_url="https://www.instagram.com/a_official/",
            other_sns="https://www.youtube.com/@a_official",
        )
    )
    assert lead.email_source_url == page


@pytest.mark.parametrize(
    "page",
    [
        "https://meibo.example.com/companies/a",  # 名簿サイト
        "https://www.a.example.jp.evil.example/contact",  # なりすましのドメイン
        "https://www.instagram.com/someone_else/",  # 他人の Instagram
        "https://www.youtube.com/@someone_else",  # 他人の SNS
    ],
)
def test_directory_and_third_party_pages_are_rejected(page: str) -> None:
    with pytest.raises(ValidationError) as e:
        leads.parse_input(
            _obj(
                email_source_url=page,
                instagram_url="https://www.instagram.com/a_official/",
                other_sns="https://www.youtube.com/@a_official",
            )
        )
    assert "名簿サイト" in e.value.hint


def test_instagram_only_business_must_publish_on_its_own_profile() -> None:
    insta = {
        "company": "B",
        "url": "https://www.instagram.com/b_trainer/",
        "source_url": "https://www.instagram.com/b_trainer/",
        "email": "b@gmail.example",
    }
    ok = leads.parse_input({**insta, "email_source_url": "https://www.instagram.com/b_trainer/"})
    assert ok.email == "b@gmail.example"
    with pytest.raises(ValidationError):
        leads.parse_input({**insta, "email_source_url": "https://www.instagram.com/other/"})
    with pytest.raises(ValidationError):  # Instagram のドメインというだけでは本人のページではない
        leads.parse_input({**insta, "email_source_url": "https://www.instagram.com/explore/"})


def test_merge_and_update_keep_email_and_source_together(conn: sqlite3.Connection) -> None:
    lead = leads.add_lead(conn, leads.parse_input(_obj(email=None)))
    assert lead["email"] is None and lead["eligibility"] == "no_contact"
    merged = leads.add_lead(conn, leads.parse_input(_obj()))
    assert merged["email_source_url"] == "https://www.a.example.jp/contact"
    assert merged["eligibility"] == "ok"
    with pytest.raises(ValidationError):
        leads.update_lead(
            conn, int(lead["id"]), {"email_source_url": "https://meibo.example.com/a"}
        )
    out = leads.update_lead(
        conn,
        int(lead["id"]),
        {"email": "sales@a.example.jp", "email_source_url": "https://www.a.example.jp/recruit"},
    )
    assert (out["email"], out["email_source_url"]) == (
        "sales@a.example.jp",
        "https://www.a.example.jp/recruit",
    )
    with pytest.raises(ValidationError):  # 掲載ページなしでアドレスだけを変えることはできない
        leads.update_lead(
            conn, int(lead["id"]), {"email": "x@a.example.jp", "email_source_url": None}
        )
    # 古いデータで掲載ページが空のとき、同じアドレスで掲載ページだけを補える
    conn.execute("UPDATE leads SET email_source_url = NULL")
    again = leads.add_lead(
        conn,
        leads.parse_input(
            _obj(email="sales@a.example.jp", email_source_url="https://www.a.example.jp/recruit")
        ),
    )
    assert again["email_source_url"] == "https://www.a.example.jp/recruit"
