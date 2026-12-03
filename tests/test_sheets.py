"""スプレッドシートへの書き出し（クライアント仕様書 9章）と、評価・商談の取り込み。"""

from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path

import pytest

from salesai import cli, drafts, leads, report, sender, sheets, strategy
from salesai.paths import Paths
from tests.conftest import (
    NOT_EXCLUDED,
    UNCHECKED,
    FakeClock,
    add_approved_draft,
    add_lead,
    set_sender,
)


def test_seven_tabs_in_spec_order(conn: sqlite3.Connection, home: Paths) -> None:
    tabs = sheets.build(conn, home.strategy)
    assert list(tabs) == list(sheets.TABS)
    assert tabs["営業リスト"]["columns"][:3] == ["ID", "企業名・屋号", "経営者名"]


def test_sales_list_marks_unknown_and_never_guesses(conn: sqlite3.Connection, home: Paths) -> None:
    add_lead(conn, 1, category="A", fit_score=80, fit_reason="業種: 30", revenue="未確認")
    t = sheets.sales_list(conn)
    row = dict(zip(t["columns"], t["rows"][0], strict=True))
    assert row["事業カテゴリー"] == "スクール・養成講座の運営者"
    assert row["年商"] == "未確認" and row["経営者名"] == "未確認" and row["確認状況"] == "未確認"
    assert row["営業適合スコア"] == "80" and row["送信可否"] == "送信可"
    assert row["営業ステータス"] == "未対応" and row["クライアント評価"] == ""


def test_instagram_tab_has_references_and_candidates(conn: sqlite3.Connection, home: Paths) -> None:
    refs = home.strategy / "references.md"
    refs.write_text(
        refs.read_text("utf-8").replace(
            "- （まだ決めていない）", "- https://www.instagram.com/instagram/"
        ),
        encoding="utf-8",
    )
    leads.add_lead(
        conn,
        leads.parse_input(
            {
                "company": "B",
                "url": "https://www.instagram.com/trainer_b/",
                "source_url": "https://www.instagram.com/trainer_b/",
                "source": "instagram",
                "similarity_score": 80,
                "similarity_reason": "養成講座＋開業支援",
            }
        ),
    )
    rows = sheets.instagram_targets(conn, home.strategy)["rows"]
    assert [r[1] for r in rows] == ["参考", "候補"]
    assert rows[0][3] == "@instagram" and rows[1][3] == "@trainer_b"


def test_mail_reply_deal_and_analysis_tabs(
    conn: sqlite3.Connection, home: Paths, clock: FakeClock
) -> None:
    from datetime import UTC, datetime

    from salesai import accounts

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
    d = add_approved_draft(conn, 1)
    sender.run(conn, dry_run=True, clock=clock, sleep=clock.sleep)
    mail = sheets.mail_management(conn)["rows"]
    assert mail[0][0] == d["id"] and mail[0][6] == "送信済み" and mail[0][9] == "はい"
    leads.set_deal(conn, d["lead_id"], "meeting_set", "12/5 14時")
    deals = sheets.replies_and_deals(conn)["rows"]
    assert deals[0][5] == "商談設定済み" and deals[0][6] == "12/5 14時"
    analysis = dict(sheets.analysis(conn)["rows"])
    assert analysis["収集企業数"] == 1 and analysis["商談獲得数"] == 1
    settings_rows = dict(sheets.system_settings(conn, home.strategy)["rows"])
    assert settings_rows["全体の1日上限（実効）"] == 50  # アドレス1つ × 50通


def test_form_tab(conn: sqlite3.Connection) -> None:
    add_lead(conn, 1, email=None, form_url="https://company1.example.jp/contact")
    add_lead(
        conn,
        2,
        email=None,
        form_url="https://company2.example.jp/contact",
        no_solicit_text="営業お断り",
    )
    rows = sheets.form_management(conn)["rows"]
    assert [r[3] for r in rows] == ["可", "営業お断り"]


def test_funnel_want_rate(conn: sqlite3.Connection) -> None:
    for n, ev in ((1, "want"), (2, "want"), (3, "no"), (4, None)):
        add_lead(conn, n, category="B")
        if ev:
            leads.set_client_eval(conn, n, ev)
    f = report.funnel(conn)
    assert (f["leads"], f["evaluated"], f["want"]) == (4, 3, 2)
    assert f["want_rate"] == round(2 / 3, 4)
    assert f["by_category"][0]["key"] == "オンライン講座・コンテンツの販売者"


def test_cli_sheet_export_feedback_and_deal(
    home: Paths, capsys: pytest.CaptureFixture[str]
) -> None:
    def run(*args: str) -> dict[str, object]:
        code = cli.main([*args, "--json"])
        out = json.loads(capsys.readouterr().out)
        assert code == 0, out
        return out["data"]  # type: ignore[no-any-return]

    run("init")
    run(
        "lead",
        "add",
        "--data",
        json.dumps(
            {
                "company": "A",
                "url": "https://a.example.jp",
                "source_url": "https://a.example.jp",
                "email": "info@a.example.jp",
                "email_source_url": "https://a.example.jp/contact",
                "category": "C",
                "priority_checks": UNCHECKED,
                "exclusion_checks": NOT_EXCLUDED,
            }
        ),
    )
    run("lead", "update", "--data", json.dumps({"id": 1, "fit_score": 60, "fit_reason": "x"}))
    run(
        "lead",
        "feedback",
        "--data",
        json.dumps([{"id": 1, "evaluation": "営業したい", "note": "最優先"}]),
    )
    run("deal", "set", "--data", json.dumps({"lead_id": 1, "status": "replied"}))
    listed = run("lead", "list", "--client-eval", "want", "--sort", "score")
    assert listed["leads"][0]["fit_score"] == 60  # type: ignore[index]
    data = run("sheet", "export")
    assert set(data["tabs"]) == set(sheets.TABS)  # type: ignore[arg-type]
    first = Path(data["csv"][0])  # type: ignore[index]
    with first.open(encoding="utf-8-sig") as f:
        rows = list(csv.reader(f))
    assert rows[0][0] == "ID" and rows[1][1] == "A" and "営業したい" in rows[1]
    one = run("sheet", "export", "--tab", "営業分析")
    assert list(one["tabs"]) == ["営業分析"]  # type: ignore[arg-type]
    assert cli.main(["sheet", "export", "--tab", "なし", "--json"]) == 2
    capsys.readouterr()
    assert cli.main(["lead", "feedback", "--data", '[{"evaluation": "want"}]', "--json"]) == 2
    capsys.readouterr()
    assert cli.main(["lead", "update", "--data", '{"fit_score": 1}', "--json"]) == 2
    capsys.readouterr()
    assert cli.main(["deal", "set", "--data", '{"status": "won"}', "--json"]) == 2
    _ = (drafts, strategy)


def _xlsx_with_evals(
    conn: sqlite3.Connection, home: Paths, evals: dict[int, tuple[str, str]]
) -> bytes:
    """書き出した .xlsx に、クライアントが評価を書き込んだ形を作る。"""
    import io

    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(sheets.to_xlsx(sheets.build(conn, home.strategy))))
    ws = wb["営業リスト"]
    header = [c.value for c in ws[1]]
    i_id, i_eval = header.index("ID") + 1, header.index("クライアント評価") + 1
    i_note = header.index("クライアントのコメント") + 1
    for r in range(2, ws.max_row + 1):
        lead_id = ws.cell(r, i_id).value
        if lead_id in evals:
            ws.cell(r, i_eval).value, ws.cell(r, i_note).value = evals[lead_id]
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_xlsx_has_all_tabs_and_keeps_text_as_text(conn: sqlite3.Connection, home: Paths) -> None:
    import io

    from openpyxl import load_workbook

    add_lead(conn, 1, business='=HYPERLINK("http://evil.example")')
    wb = load_workbook(io.BytesIO(sheets.to_xlsx(sheets.build(conn, home.strategy))))
    assert wb.sheetnames == list(sheets.TABS)
    ws = wb["営業リスト"]
    assert ws["A1"].value == "ID" and ws["A1"].font.bold and ws.freeze_panes == "A2"
    cells = [c for row in ws.iter_rows(min_row=2) for c in row if isinstance(c.value, str)]
    evil = [c for c in cells if c.value.startswith("=HYPERLINK")]
    assert evil and all(c.data_type == "s" for c in evil)  # 数式にしない


def test_csv_does_not_start_with_formula(tmp_path: Path) -> None:
    tabs = {"t": {"columns": ["a", "b", "c"], "rows": [["=1+1", "-x", "ok"], [3, None, "@a"]]}}
    (path,) = sheets.write_csv(tabs, tmp_path)
    rows = list(csv.reader(path.read_text("utf-8-sig").splitlines()))
    assert rows[1] == ["'=1+1", "'-x", "ok"] and rows[2] == ["3", "", "'@a"]


def test_feedback_from_xlsx_and_csv(conn: sqlite3.Connection, home: Paths) -> None:
    add_lead(conn, 1)
    add_lead(conn, 2)
    data = _xlsx_with_evals(conn, home, {1: ("営業したい", "最優先"), 2: ("対象外", "")})
    items = sheets.read_feedback("シート.xlsx", data)
    assert [(i["id"], i["evaluation"]) for i in items] == [(1, "営業したい"), (2, "対象外")]
    result = sheets.apply_feedback(conn, items)
    assert result["imported"] == 2 and result["by_evaluation"] == {"営業したい": 1, "営業対象外": 1}
    assert leads.get_lead(conn, 1)["client_eval_note"] == "最優先"

    text = (
        "ID,企業名・屋号,クライアント評価,クライアントのコメント\n"
        "1,A,条件次第,年商を確認\n9,X,営業したい,\nx,Y,営業したい,\n"
        "2,B,よく分からない,\n3,C,,\n"
    )
    for enc in ("utf-8-sig", "cp932"):
        items = sheets.read_feedback("営業リスト.csv", text.encode(enc))
        result = sheets.apply_feedback(conn, items)
        assert result["imported"] == 1 and len(result["skipped"]) == 3
    assert leads.get_lead(conn, 1)["client_eval"] == "conditional"
    assert any("数字ではありません" in s for s in result["skipped"])


@pytest.mark.parametrize(
    ("name", "data", "code"),
    [
        ("a.txt", b"x", "unsupported_file"),
        ("a.xlsx", b"not a zip", "unreadable_file"),
        ("a.csv", b"\xff\xfe\x00bad\x81", "unreadable_file"),
        ("a.csv", b"x" * (sheets.FEEDBACK_MAX_BYTES + 1), "file_too_large"),
        ("a.csv", "名前,評価\nA,営業したい\n".encode(), "no_header"),
        ("a.csv", "ID,名前\n1,A\n".encode(), "no_header"),
    ],
)
def test_feedback_rejects_bad_files(name: str, data: bytes, code: str) -> None:
    from salesai.errors import ValidationError

    with pytest.raises(ValidationError) as e:
        sheets.read_feedback(name, data)
    assert e.value.code == code


def test_feedback_needs_the_list_tab() -> None:
    import io

    from openpyxl import Workbook

    from salesai.errors import ValidationError

    wb = Workbook()
    wb.active.title = "別のタブ"
    buf = io.BytesIO()
    wb.save(buf)
    with pytest.raises(ValidationError) as e:
        sheets.read_feedback("a.xlsx", buf.getvalue())
    assert e.value.code == "no_feedback_tab"


def test_cli_sheet_export_xlsx(home: Paths, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["init"]) == 0
    capsys.readouterr()
    assert cli.main(["--json", "sheet", "export", "--xlsx"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert Path(out["data"]["xlsx"]).read_bytes()[:2] == b"PK"
