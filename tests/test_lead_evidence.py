"""優先条件を確かめた証拠・文面の根拠・更新の日付。"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import date
from typing import Any

import pytest

from salesai import cli, drafts, leads, pagecheck, strategy
from salesai.errors import ValidationError
from salesai.paths import Paths
from tests.conftest import NOT_EXCLUDED, UNCHECKED, add_lead

BASE = {"company": "A", "url": "https://a.example.jp", "source_url": "https://a.example.jp"}
COND = tuple(c["condition"] for c in UNCHECKED)
PROVEN = [
    {
        "condition": COND[0],
        "met": True,
        "evidence": "代表が週3回投稿",
        "url": "https://a.example.jp/news/",
    },
    UNCHECKED[1],
]


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, Any]:
    code = cli.main([*args, "--json"])
    return code, json.loads(capsys.readouterr().out)


def test_priorities_are_read_without_examples_and_blanks() -> None:
    text = (
        "## 優先条件\n説明\n- 更新が止まっている\n- （ここに書く）\n<!-- - 例 -->\n"
        "## 地域\n- 全国\n"
    )
    assert strategy.parse_priorities(text) == ("更新が止まっている",)
    assert strategy.parse_priorities("## 地域\n- 全国\n") == ()


@pytest.mark.parametrize(
    "checks",
    [
        "文字",
        [{"condition": COND[0], "met": True}],  # 事実もページもない
        [{"condition": COND[0], "met": False, "evidence": "毎月更新", "url": "なし"}],
        [{"condition": COND[0], "met": "yes"}],
        [{"condition": COND[0], "met": 1, "evidence": "x", "url": "https://a.jp/"}],
        [{"condition": "", "met": None}],
    ],
)
def test_checks_need_a_fact_and_a_page(checks: Any) -> None:
    with pytest.raises(ValidationError):
        leads.parse_input({**BASE, "priority_checks": checks})


def test_every_condition_must_be_checked_and_unproven_is_not_priority() -> None:
    lead = leads.parse_input(
        {**BASE, "priority_checks": UNCHECKED, "fit_score": 90, "fit_reason": "業種: 40"}
    )
    capped = leads.apply_priorities(lead, COND)
    assert capped.fit_score == leads.UNPROVEN_SCORE_MAX and "証拠がない" in capped.fit_reason
    proven = leads.parse_input(
        {**BASE, "priority_checks": PROVEN, "fit_score": 90, "fit_reason": "業種: 40"}
    )
    assert leads.apply_priorities(proven, COND) == proven
    low = replace(lead, fit_score=50)
    assert leads.apply_priorities(low, COND) == low
    assert leads.apply_priorities(replace(lead, priority_checks=""), ()).fit_score == 90
    for bad in ("", json.dumps([{**UNCHECKED[0], "condition": "別の条件"}], ensure_ascii=False)):
        with pytest.raises(ValidationError) as e:
            leads.apply_priorities(replace(lead, priority_checks=bad), COND)
        assert e.value.code == "priority_checks_required"


def test_cli_caps_scores_on_add_and_update(home: Paths, capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "init")
    item = {
        **BASE,
        "priority_checks": UNCHECKED,
        "exclusion_checks": NOT_EXCLUDED,
        "fit_score": 90,
        "fit_reason": "業種: 40",
    }
    code, out = run(capsys, "lead", "add", "--data", json.dumps(item))
    assert code == 0 and out["data"]["leads"][0]["fit_score"] == 69
    up: dict[str, Any] = {"id": 1, "fit_score": 95, "fit_reason": "x"}
    code, out = run(capsys, "lead", "update", "--data", json.dumps(up))
    assert out["data"]["leads"][0]["fit_score"] == 69
    up["priority_checks"] = PROVEN
    code, out = run(capsys, "lead", "update", "--data", json.dumps(up))
    assert out["data"]["leads"][0]["fit_score"] == 95
    code, out = run(capsys, "lead", "add", "--data", json.dumps(BASE))
    assert code == 2


def test_screen_shows_checks_and_survives_broken_records() -> None:
    assert leads.priority_list(json.dumps(PROVEN))[0]["met"] is True
    for broken in ("", "{", '"x"', "[1]", None):
        assert leads.priority_list(broken) == []


@pytest.mark.parametrize(
    ("memo", "ok"),
    [
        ("2026年に新工場を開設（https://a.example.jp/news/）", True),
        ("", False),
        ("新工場を開設したとのこと（URL なし）", False),
        ("https://a.example.jp/", False),
        ("会社（https://a.example.jp/）", False),
    ],
)
def test_grounds_need_a_fact_and_its_page(memo: str, ok: bool) -> None:
    assert leads.has_grounds({"memo": memo}) is ok


def test_drafts_need_grounds_and_advice_asks_to_use_them(
    home: Paths, conn: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_lead(conn, 1, memo="")
    body = "株式会社テスト1様\n新築・リフォームまで幅広く対応されている点を拝見しました。"
    data = json.dumps({"lead_id": 1, "subject": "件名", "body": body})
    code, out = run(capsys, "draft", "put", "--data", data)
    assert code != 0 and out["error"]["code"] == "no_grounds"
    memo = "中庭のある家を2026年に公開（https://www.company1.example.jp/works/）"
    run(capsys, "lead", "update", "--data", json.dumps({"id": 1, "memo": memo}))
    code, out = run(capsys, "draft", "put", "--data", data)
    assert drafts.NO_GROUNDS_USED in out["data"]["drafts"][0]["advice"]
    better = {"draft_id": 1, "subject": "件名", "body": "「中庭のある家」を公開された点を拝見"}
    code, out = run(capsys, "draft", "put", "--data", json.dumps(better))
    assert code == 0 and drafts.NO_GROUNDS_USED not in out["data"]["drafts"][0]["advice"]


def test_same_company_with_two_sites_gets_one_draft(
    home: Paths, conn: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    a = add_lead(conn, 1, company="有限会社見本建設", region="東京都八王子市")
    b = add_lead(conn, 2, company="見本建設 有限会社", region="東京都八王子市")
    c = add_lead(conn, 3, company="有限会社見本建設", region="大阪府大阪市")
    for lead, want in ((a, ""), (b, "same_company"), (c, "")):
        data = json.dumps({"lead_id": lead["id"], "subject": "件名", "body": "新工場の開設を拝見"})
        _, out = run(capsys, "draft", "put", "--data", data)
        assert (out.get("error") or {}).get("code", "") == want


def test_latest_date_ignores_today_and_the_future() -> None:
    today = date(2026, 12, 2)
    text = "２０２４年５月２日 公開 / 2026.12.02 / 2027-01-01 / 2025/13/40 / 2023-1-5"
    assert pagecheck.latest_date(text, today) == "2024-05-02"
    assert pagecheck.latest_date("© 2026 見本工務店", today) is None


@pytest.mark.parametrize(
    "text",
    [
        "設立 2009年6月1日",
        "創業：2009/6/1",
        "建設業許可 2024年3月1日",
        "制定日：2024年4月1日",
        "2024年4月1日 制定",
        "2024年4月1日（改定）",
    ],
)
def test_founding_and_policy_dates_are_not_updates(text: str) -> None:
    today = date(2026, 12, 2)
    assert pagecheck.latest_date(text, today) is None
    assert pagecheck.latest_date(f"{text} 施工事例を公開 2021.04.05", today) == "2021-04-05"


def test_precheck_reads_cases_and_reports_the_newest_page() -> None:
    top = "<a href='/works/'>施工事例</a><a href='/news/'>お知らせ</a><p>2020年1月1日</p>"
    pages = {
        "https://a.jp/": top,
        "https://a.jp/works/": "<p>2023.04.10 中庭の家</p>",
        "https://a.jp/news/": "<p>2025年8月1日 夏季休業</p>",
    }

    def get(url: str) -> str:
        if url not in pages:
            raise OSError
        return pages[url]

    r = pagecheck.precheck("https://a.jp/", get, lambda s: None, date(2026, 12, 2))
    assert r["latest_update"] == {"date": "2025-08-01", "url": "https://a.jp/news/"}
    by_kind = {p["kind"]: p.get("latest_date") for p in r["pages"]}  # type: ignore[attr-defined]
    assert by_kind["cases"] == "2023-04-10" and by_kind["top"] == "2020-01-01"


# ---- メモの事実と優先条件の証拠を、ページで照合する -------------------------------------

PAGES = {
    "https://a.example.jp/works/": "施工事例 2017年1月31日 キッチン改修"
    " ビフォーアフター写真で課題と要望を紹介",
    "https://a.example.jp/copy/": "施工事例 2025年 S様邸 Copyright © 2026年 A",
    "https://a.example.jp/company/": "会社概要 設立 2009年6月1日 資本金300万円 豊島区で内装工事",
    "https://a.example.jp/news/": "お知らせ 2026.06.19 新社屋完成に伴う事務所移転のお知らせ"
    " 2024.05.02 夏季休業",
}


def reader(url: str) -> str:
    if url not in PAGES:
        raise OSError("読めない")
    return PAGES[url]


@pytest.mark.parametrize(
    ("url", "claim", "updates_only", "result"),
    [
        ("https://a.example.jp/works/", "施工事例の最新は2017年1月31日", True, "ok"),
        ("https://a.example.jp/works/", "施工事例の最新は2016年4月", True, "missing"),
        ("https://a.example.jp/company/", "最新の日付は2009年6月", True, "missing"),  # 設立日
        ("https://a.example.jp/company/", "2009年6月設立", False, "ok"),
        (
            "https://a.example.jp/news/",
            "お知らせの最新は2024年5月",
            True,
            "missing",
        ),  # もっと新しい
        ("https://a.example.jp/news/", "2026年6月に新社屋完成に伴う移転を告知", False, "ok"),
        (
            "https://a.example.jp/works/",
            "ビフォーアフター写真で、課題・要望を紹介している",
            False,
            "ok",
        ),
        ("https://a.example.jp/works/", "屋上緑化と太陽光発電の大規模工事を受注", False, "missing"),
        (
            "https://a.example.jp/works/",
            "A の施工事例",
            False,
            "ok",
        ),  # 会社名と一般の言葉は照合しない
        ("https://a.example.jp/news/", "令和8年6月に事務所を移転", False, "ok"),  # 和暦
        ("https://a.example.jp/news/", "お知らせの最新は2026年", True, "ok"),  # 年だけ
        ("https://a.example.jp/news/", "お知らせの最新は2024年", True, "missing"),  # もっと新しい年
        ("https://a.example.jp/news/", "2023年に移転", False, "missing"),  # ページにない年
        (
            "https://a.example.jp/copy/",
            "施工事例の最新は2025年",
            True,
            "ok",
        ),  # 著作権表示の年は数えない
        ("https://a.example.jp/works/", "浴室とトイレの改修事例", False, "missing"),
        ("https://a.example.jp/gone/", "何か", False, "unreadable"),
    ],
)
def test_claims_are_matched_on_the_page(
    url: str, claim: str, updates_only: bool, result: str
) -> None:
    got = pagecheck.confirm_claim(url, claim, ignore="A", updates_only=updates_only, reader=reader)
    assert got == result


def test_memo_is_split_into_facts_and_pages() -> None:
    memo = (
        "新社屋が完成（https://a.example.jp/news/）。キッチン改修の事例 https://a.example.jp/works/"
    )
    assert leads.memo_facts(memo) == [
        ("新社屋が完成", "https://a.example.jp/news/"),
        ("キッチン改修の事例", "https://a.example.jp/works/"),
    ]
    assert leads.memo_facts("URL のないメモ") == []


def test_memo_needs_at_least_one_fact_on_its_page(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pagecheck, "fetch_page", lambda u: (reader(u), ""))
    good = "新社屋完成に伴う事務所移転を告知（https://a.example.jp/news/）"
    wrong = "屋上緑化と太陽光発電の工事を受注（https://a.example.jp/works/）"
    assert leads.verify_claims("A", good, None) == (None, [])
    _, notes = leads.verify_claims("A", good + wrong, None)
    assert len(notes) == 1 and "屋上緑化" in notes[0]
    with pytest.raises(ValidationError) as e:
        leads.verify_claims("A", wrong, None)
    assert e.value.code == "memo_not_on_page" and "屋上緑化" in (e.value.hint or "")
    # 読めないページは、確かめずに通す
    assert leads.verify_claims("A", "何かの事実を確認（https://a.example.jp/gone/）", None)[1] == []


def test_priority_evidence_not_on_the_page_becomes_unchecked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pagecheck, "fetch_page", lambda u: (reader(u), ""))
    checks = [
        {
            "condition": COND[0],
            "met": True,
            "evidence": "最新日付は2009年6月",
            "url": "https://a.example.jp/company/",
        },
        {
            "condition": COND[1],
            "met": False,
            "evidence": "2026年6月19日に更新",
            "url": "https://a.example.jp/news/",
        },
    ]
    fixed, notes = leads.verify_claims("A", "", checks)
    assert fixed is not None
    assert fixed[0]["met"] is None and fixed[0]["evidence"].startswith("（ページで確かめられず）")
    assert fixed[1] == checks[1] and len(notes) == 1 and COND[0] in notes[0]


def _add(capsys: pytest.CaptureFixture[str], **extra: Any) -> tuple[int, Any]:
    item = {
        **BASE,
        "priority_checks": UNCHECKED,
        "exclusion_checks": NOT_EXCLUDED,
        "form_url": "https://a.example.jp/contact/",
        "memo": "新社屋完成に伴う事務所移転（https://a.example.jp/news/）",
        **extra,
    }
    return run(capsys, "lead", "add", "--data", json.dumps(item, ensure_ascii=False))


def test_cli_checks_claims_on_add(
    home: Paths, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run(capsys, "init")
    monkeypatch.setattr(pagecheck, "fetch_page", lambda u: (reader(u), ""))
    code, out = _add(capsys, memo="屋上緑化の工事を受注（https://a.example.jp/works/）")
    assert code != 0 and out["error"]["code"] == "claims_not_verified"
    checks = [
        {
            **UNCHECKED[0],
            "met": True,
            "evidence": "施工日記の画像が2016年4月",
            "url": "https://a.example.jp/works/",
        },
        UNCHECKED[1],
    ]
    code, out = _add(capsys, priority_checks=checks, fit_score=90, fit_reason="業種: 40")
    lead = out["data"]["leads"][0]
    assert code == 0 and lead["fit_score"] == 69 and lead["counted"] is True
    assert "未確認にしました" in lead["notes"][0]
    assert leads.priority_list(lead["priority_checks"])[0]["met"] is None
    # 後から書き足すときも確かめる
    code, out = run(
        capsys,
        "lead",
        "update",
        "--data",
        json.dumps(
            {"id": lead["id"], "memo": "屋上緑化（https://a.example.jp/works/）"},
            ensure_ascii=False,
        ),
    )
    assert code != 0 and out["error"]["code"] == "memo_not_on_page"


def test_low_scores_are_not_counted(home: Paths, capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "init")
    code, out = _add(capsys, fit_score=23, fit_reason="業種: 20")
    lead = out["data"]["leads"][0]
    assert code == 0 and lead["counted"] is False and "40点未満" in lead["notes"][-1]
    assert run(capsys, "lead", "today")[1]["data"]["stock"] == {"email": 0, "form": 0}


# ---- 足切り・除外の条件 ---------------------------------------------------------------


def test_exclusions_skip_what_the_script_checks_itself() -> None:
    text = (
        "## 足切り\n- 大手チェーン\n- （ここに書く）\n<!-- - 例 -->\n"
        "## 除外条件\n- サイトに「営業お断り」の表記がある\n"
        "- 公開メールアドレスも問い合わせフォームもない\n"
        "- 既存顧客\n- 実在が確認できない事業者\n- 同業\n- 大手チェーン\n"
    )
    assert strategy.parse_exclusions(text) == ("大手チェーン", "同業")
    assert strategy.parse_exclusions("## 地域\n- 全国\n") == ()
    assert leads.exclusion_reason(None, ()) is None  # 条件がなければ記録は要らない


def test_excluded_leads_are_not_added_and_recorded(
    home: Paths, capsys: pytest.CaptureFixture[str]
) -> None:
    run(capsys, "init")
    code, out = _add(capsys, exclusion_checks=NOT_EXCLUDED[:2])
    assert code != 0 and "exclusion_checks_required" in json.dumps(out, ensure_ascii=False)
    no_proof = [{**NOT_EXCLUDED[0], "met": True}, *NOT_EXCLUDED[1:]]
    code, out = _add(capsys, exclusion_checks=no_proof)
    assert code != 0 and "exclusion_checks_required" in json.dumps(out, ensure_ascii=False)
    big = [
        {
            **NOT_EXCLUDED[0],
            "met": True,
            "evidence": "従業員340名、全国20拠点",
            "url": "https://a.example.jp/company/",
        },
        *NOT_EXCLUDED[1:],
    ]
    code, out = _add(capsys, exclusion_checks=big)
    assert code != 0 and '"excluded"' in json.dumps(out)
    seen = run(capsys, "lead", "seen", "--domains", "https://a.example.jp")[1]["data"]
    assert "除外: 大手チェーン" in json.dumps(seen, ensure_ascii=False)
    assert run(capsys, "lead", "list")[1]["data"]["leads"] == []
