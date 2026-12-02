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
from tests.conftest import UNCHECKED, add_lead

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
    item = {**BASE, "priority_checks": UNCHECKED, "fit_score": 90, "fit_reason": "業種: 40"}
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
