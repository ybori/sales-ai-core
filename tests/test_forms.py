"""フォーム営業（イシュー #31〜#34）。T-09、T-16。

実際のブラウザ（Chromium）で試験用フォームに送る。
"""

from __future__ import annotations

import json
import sqlite3
import urllib.request
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from salesai import accounts, drafts, formfill, formmap, leads, rules, sender, settings, strategy
from salesai.errors import NotFoundError, StateError, ValidationError
from tests.conftest import NOT_EXCLUDED, UNCHECKED, FakeClock, set_sender
from tests.support.forms import PAGES, LocalForms

LIMITS = strategy.Limits(40, 500)


@pytest.fixture
def site() -> Iterator[LocalForms]:
    with LocalForms() as s:
        yield s


def test_t31_five_test_forms_start(site: LocalForms) -> None:
    for path in PAGES:
        with urllib.request.urlopen(site.url(path)) as res:  # noqa: S310
            html = res.read().decode()
        assert "<form" in html
    assert "g-recaptcha" in urllib.request.urlopen(site.url("/captcha")).read().decode()  # noqa: S310
    assert "maxlength='200'" in urllib.request.urlopen(site.url("/limit")).read().decode()  # noqa: S310


def form_map(lead_id: int, url: str, **over: Any) -> dict[str, Any]:
    m: dict[str, Any] = {
        "lead_id": lead_id,
        "form_url": url,
        "fields": [
            {"selector": "#company", "value": "sender_company"},
            {"selector": "#name", "value": "sender_name"},
            {"selector": "#email", "value": "sender_email"},
            {"selector": "#kind", "select": "その他"},
            {"selector": "#message", "value": "body"},
            {"selector": "#agree", "check": True},
        ],
        "submit": "#submit",
        "success_text": "送信完了",
    }
    m.update(over)
    return m


def form_lead(conn: sqlite3.Connection, url: str, n: int = 1) -> dict[str, Any]:
    # 事業者のサイトは別のドメイン、フォームは試験用（127.0.0.1）にある
    return leads.add_lead(
        conn,
        leads.parse_input(
            {
                "company": f"株式会社フォーム{n}",
                "url": f"https://form{n}.example.jp/",
                "source_url": url,
                "form_url": url,
                "business": "パーソナルジム運営",
            }
        ),
    )


@pytest.fixture
def ready(conn: sqlite3.Connection) -> sqlite3.Connection:
    set_sender(conn)
    accounts.add_account(
        conn,
        address="me@sender.example",
        password="p",
        kind="smtp",
        host="127.0.0.1",
        port=1,
        security="plain",
        now=datetime(2026, 1, 1, tzinfo=UTC),
    )
    return conn


def approved_form_draft(
    conn: sqlite3.Connection,
    site: LocalForms,
    path: str,
    n: int = 1,
    body: str = "フォームからのご案内です。",
    **map_over: Any,
) -> dict[str, Any]:
    url = site.url(path)
    lead = form_lead(conn, url, n)
    formmap.put(conn, form_map(int(lead["id"]), url, **map_over))
    d = drafts.put_draft(
        conn, {"lead_id": lead["id"], "channel": "form", "subject": "ご案内", "body": body}, LIMITS
    )
    return drafts.approve(conn, int(d["id"]))


def send(conn: sqlite3.Connection, clock: FakeClock, tmp_path: Path, **kw: Any) -> sender.Report:
    return sender.run(
        conn,
        clock=clock,
        sleep=clock.sleep,
        channel="form",
        screenshots_dir=tmp_path / "shots",
        **kw,
    )


# ---- #32 対応表 ----------------------------------------------------------------------------


def test_form_map_validation(conn: sqlite3.Connection) -> None:
    lead = form_lead(conn, "https://f.example.jp/contact")
    lid = int(lead["id"])
    bad_cases = [
        ({"fields": []}, "fields"),
        ({"submit": ""}, "submit"),
        ({"fields": [{"selector": "#m", "value": "password"}]}, "value"),
        (
            {"fields": [{"selector": "#m", "value": "body"}, {"selector": "#n", "value": "body"}]},
            "ちょうど1つ",
        ),
        ({"fields": [{"selector": "#m", "value": "body", "fixed": "x"}]}, "1つ"),
        (
            {"fields": [{"selector": "#a", "check": False}, {"selector": "#m", "value": "body"}]},
            "check",
        ),
        ({"char_limit": 0}, "char_limit"),
        ({"extra": 1}, "知らない項目"),
        ({"form_url": "ftp://x"}, "form_url"),
    ]
    for over, word in bad_cases:
        with pytest.raises(ValidationError) as e:
            formmap.put(conn, form_map(lid, "https://f.example.jp/contact", **over))
        assert word in e.value.hint, (over, e.value.hint)
    with pytest.raises(ValidationError):
        formmap.put(conn, form_map(lid, "https://f.example.jp/other"))  # リードのフォームと違う
    with pytest.raises(NotFoundError):
        formmap.put(conn, form_map(999, "https://f.example.jp/contact"))
    saved = formmap.put(conn, form_map(lid, "https://f.example.jp/contact", char_limit=300))
    assert formmap.get(conn, lid) == saved and saved["char_limit"] == 300
    assert formmap.get(conn, 12345) is None


def test_form_map_with_captcha_marks_lead(conn: sqlite3.Connection) -> None:
    lead = form_lead(conn, "https://f.example.jp/contact")
    formmap.put(conn, form_map(int(lead["id"]), "https://f.example.jp/contact", captcha=True))
    assert leads.get_lead(conn, int(lead["id"]))["eligibility"] == "captcha"


def test_form_map_requires_form_url(conn: sqlite3.Connection) -> None:
    from tests.conftest import add_lead

    lead = add_lead(conn, 1)
    with pytest.raises(ValidationError):
        formmap.put(conn, form_map(int(lead["id"]), "https://www.company1.example.jp/contact"))


# ---- #33 フォーム送信 ----------------------------------------------------------------------


def test_normal_form_is_submitted(
    ready: sqlite3.Connection, site: LocalForms, clock: FakeClock, tmp_path: Path
) -> None:
    d = approved_form_draft(ready, site, "/normal")
    report = send(ready, clock, tmp_path)
    assert [i.result for i in report.items] == ["sent"], report.items[0].error
    assert len(site.submissions) == 1
    got = site.submissions[0]
    assert got["company"] == "テスト株式会社" and got["name"] == "山田 太郎"
    assert got["email"] == "me@sender.example" and got["kind"] == "other" and got["agree"] == "1"
    assert got["message"].startswith("フォームからのご案内です。")
    assert "お知らせください" in got["message"]  # 送信者情報と停止の方法が付く
    assert (tmp_path / "shots" / f"{d['id']}_before.png").is_file()
    assert (tmp_path / "shots" / f"{d['id']}_after.png").is_file()
    row = ready.execute("SELECT * FROM sends").fetchone()
    assert row["channel"] == "form" and row["result"] == "sent" and row["account_id"] is None
    assert drafts.get_draft(ready, int(d["id"]))["status"] == "sent"


def test_form_with_confirm_screen(
    ready: sqlite3.Connection, site: LocalForms, clock: FakeClock, tmp_path: Path
) -> None:
    approved_form_draft(ready, site, "/confirm", confirm="#send")
    report = send(ready, clock, tmp_path)
    assert [i.result for i in report.items] == ["sent"], report.items[0].error
    assert site.submissions[0]["path"] == "/confirm/post"


def test_t09_captcha_form_is_not_sent(
    ready: sqlite3.Connection, site: LocalForms, clock: FakeClock, tmp_path: Path
) -> None:
    """対応表に CAPTCHA がなくても、ページを開いた時点で見つけたら送らない。"""
    d = approved_form_draft(ready, site, "/captcha")
    report = send(ready, clock, tmp_path)
    assert [i.result for i in report.items] == ["failed"]
    assert "CAPTCHA" in report.items[0].error and site.submissions == []
    lead = leads.get_lead(ready, int(d["lead_id"]))
    assert lead["eligibility"] == "captcha" and "R-09" in lead["eligibility_evidence"]
    assert "R-09" in ready.execute("SELECT error FROM sends").fetchone()[0]


def test_no_solicit_form_is_not_sent(
    ready: sqlite3.Connection, site: LocalForms, clock: FakeClock, tmp_path: Path
) -> None:
    d = approved_form_draft(ready, site, "/nosales")
    report = send(ready, clock, tmp_path)
    assert [i.result for i in report.items] == ["failed"] and site.submissions == []
    assert leads.get_lead(ready, int(d["lead_id"]))["eligibility"] == "no_solicit"


def test_t16_text_over_form_limit_is_not_sent(
    ready: sqlite3.Connection, site: LocalForms, clock: FakeClock, tmp_path: Path
) -> None:
    # 対応表に上限がなくても、入力欄の maxlength を超えるなら送らない
    approved_form_draft(ready, site, "/limit", body="あ" * 190)
    report = send(ready, clock, tmp_path)
    assert [i.result for i in report.items] == ["failed"] and site.submissions == []
    assert "上限" in report.items[0].error
    # 対応表に上限があれば、ブラウザを開く前に固定ルール R-09 で止まる
    approved_form_draft(ready, site, "/normal", n=2, body="い" * 100)
    ready.execute("UPDATE form_maps SET char_limit = 120 WHERE lead_id = 2")
    report = send(ready, clock, tmp_path)
    assert [i.result for i in report.items] == ["skipped"]
    assert report.items[0].reasons[0]["rule"] == "R-09"


def test_dry_run_fills_but_does_not_submit(
    ready: sqlite3.Connection, site: LocalForms, clock: FakeClock, tmp_path: Path
) -> None:
    d = approved_form_draft(ready, site, "/normal")
    report = send(ready, clock, tmp_path, dry_run=True)
    assert [i.result for i in report.items] == ["sent"] and site.submissions == []
    assert (tmp_path / "shots" / f"{d['id']}_before.png").is_file()
    assert ready.execute("SELECT dry_run FROM sends").fetchone()[0] == 1


def test_form_daily_cap(
    ready: sqlite3.Connection, site: LocalForms, clock: FakeClock, tmp_path: Path
) -> None:
    settings.set_value(ready, "daily_cap_forms", "1")
    approved_form_draft(ready, site, "/normal", n=1)
    approved_form_draft(ready, site, "/normal", n=2)
    report = send(ready, clock, tmp_path, dry_run=True)
    assert [i.result for i in report.items] == ["sent", "skipped"]
    assert report.items[1].reasons[0]["rule"] == "R-04"
    with pytest.raises(ValidationError):
        settings.set_value(ready, "daily_cap_forms", str(rules.HARD_MAX_FORMS_PER_DAY + 1))


def test_broken_selector_fails_safely(
    ready: sqlite3.Connection, site: LocalForms, clock: FakeClock, tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setattr(formfill, "TIMEOUT_MS", 1500)
    approved_form_draft(ready, site, "/normal", submit="#no-such-button")
    report = send(ready, clock, tmp_path)
    assert [i.result for i in report.items] == ["failed"] and site.submissions == []
    assert "失敗" in report.items[0].error


def test_preview_and_missing_map(
    ready: sqlite3.Connection, site: LocalForms, clock: FakeClock, tmp_path: Path
) -> None:
    approved_form_draft(ready, site, "/normal")
    report = send(ready, clock, tmp_path, preview=True)
    assert [i.result for i in report.items] == ["would_send"]
    ready.execute("DELETE FROM form_maps")
    report = send(ready, clock, tmp_path)
    assert [i.result for i in report.items] == ["skipped"]
    assert report.items[0].reasons[0]["rule"] == "R-09"


def test_submit_requires_form_clearance(tmp_path: Path) -> None:
    from tests.test_rules import ctx

    mail_clearance = rules.evaluate(ctx()).clearance
    assert mail_clearance is not None
    with pytest.raises(PermissionError):
        formfill.submit(
            mail_clearance,
            form_map(1, "https://x.example.jp/c"),
            {"body": "x"},
            shots_dir=tmp_path,
            dry_run=True,
        )
    from tests.test_rules import fctx

    form_clearance = rules.evaluate(fctx()).clearance
    assert form_clearance is not None
    with pytest.raises(PermissionError):  # 判定したフォームと別のフォームには送れない
        formfill.submit(
            form_clearance,
            form_map(1, "https://other.example.jp/c"),
            {"body": "x"},
            shots_dir=tmp_path,
            dry_run=True,
        )


# ---- #34 承認待ち画面のフォーム対応 ---------------------------------------------------------


def test_form_draft_over_limit_cannot_be_approved(
    ready: sqlite3.Connection, site: LocalForms
) -> None:
    url = site.url("/normal")
    lead = form_lead(ready, url)
    reserve = drafts.form_footer_length(ready)
    formmap.put(ready, form_map(int(lead["id"]), url, char_limit=50 + reserve))
    d = drafts.put_draft(
        ready, {"lead_id": lead["id"], "channel": "form", "subject": "s", "body": "あ" * 50}, LIMITS
    )
    ready.execute("UPDATE form_maps SET char_limit = ?", (40 + reserve,))  # 後から上限が下がった
    with pytest.raises(StateError) as e:
        drafts.approve(ready, int(d["id"]))
    assert "40 文字" in e.value.message
    assert drafts.body_limit(ready, d, LIMITS) == 40


def test_form_draft_needs_form_url(conn: sqlite3.Connection) -> None:
    from tests.conftest import add_lead

    lead = add_lead(conn, 1)
    with pytest.raises(ValidationError):
        drafts.put_draft(
            conn, {"lead_id": lead["id"], "channel": "form", "subject": "s", "body": "b"}, LIMITS
        )


def test_cli_form_map_put(home: Any, capsys: pytest.CaptureFixture[str]) -> None:
    from salesai import cli

    assert cli.main(["init", "--json"]) == 0
    capsys.readouterr()
    assert (
        cli.main(
            [
                "lead",
                "add",
                "--json",
                "--data",
                json.dumps(
                    {
                        "company": "F",
                        "url": "https://f.example.jp",
                        "source_url": "https://f.example.jp",
                        "form_url": "https://f.example.jp/contact",
                        "business": "ジム",
                        "priority_checks": UNCHECKED,
                        "exclusion_checks": NOT_EXCLUDED,
                    }
                ),
            ]
        )
        == 0
    )
    capsys.readouterr()
    code = cli.main(
        [
            "form",
            "map-put",
            "--json",
            "--data",
            json.dumps(form_map(1, "https://f.example.jp/contact")),
        ]
    )
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["data"]["form_maps"][0]["submit"] == "#submit"
    assert cli.main(["send", "--channel", "form", "--preview", "--json"]) == 0


def test_form_signature_links_are_not_tagged(
    ready: sqlite3.Connection, clock: FakeClock, tmp_path: Path
) -> None:
    """フォームでも、目印は本文のリンクにだけ付ける。署名は入れたとおりに載せる（FR-23）。"""
    settings.set_value(ready, "sender_url", "https://sender.example/")
    url = "https://f.example.jp/contact"
    lead = form_lead(ready, url)
    formmap.put(ready, form_map(int(lead["id"]), url))
    body = "資料は https://sender.example/doc です。"
    d = drafts.put_draft(
        ready,
        {"lead_id": lead["id"], "channel": "form", "subject": "ご案内", "body": body},
        LIMITS,
    )
    drafts.approve(ready, int(d["id"]))
    sent: list[str] = []

    def submit(_c: Any, _m: Any, values: dict[str, str], **_kw: Any) -> formfill.FormResult:
        sent.append(values["body"])
        return formfill.FormResult(True)

    report = send(ready, clock, tmp_path, form_submitter=submit)
    assert [i.result for i in report.items] == ["sent"]
    assert "https://sender.example/doc?utm_source=salesai" in sent[0]
    assert sent[0].count("utm_source") == 1
    assert sent[0].endswith(rules.build_form_footer(settings.load_send_settings(ready).sender))
