"""下書きのコマンドと状態遷移（イシュー #14、#19）。T-07。"""

from __future__ import annotations

import sqlite3

import pytest

from salesai import drafts, rules, sender, strategy
from salesai.errors import NotFoundError, StateError, ValidationError
from tests.conftest import FakeClock, add_lead

LIMITS = strategy.Limits(20, 100)


def put(conn: sqlite3.Connection, lead_id: int, **kw: object) -> dict[str, object]:
    obj: dict[str, object] = {"lead_id": lead_id, "subject": "件名", "body": "本文"}
    obj.update(kw)
    return drafts.put_draft(conn, obj, LIMITS)


def test_put_records_version_and_ai_text(conn: sqlite3.Connection) -> None:
    lead = add_lead(conn, 1)
    d = put(conn, int(lead["id"]))
    assert d["status"] == "draft" and d["strategy_version"] == 1
    assert d["body_ai"] == d["body_final"] == "本文" and d["subject_ai"] == "件名"


def test_put_validates_length_and_required(conn: sqlite3.Connection) -> None:
    lead = add_lead(conn, 1)
    with pytest.raises(ValidationError) as e:
        put(conn, int(lead["id"]), subject="あ" * 21, body="")
    assert "21 文字" in e.value.hint and "body" in e.value.hint
    with pytest.raises(ValidationError):
        put(conn, int(lead["id"]), body="あ" * 101)
    with pytest.raises(ValidationError):
        put(conn, int(lead["id"]), extra="x")
    with pytest.raises(ValidationError):
        put(conn, int(lead["id"]), channel="fax")
    with pytest.raises(ValidationError):
        drafts.put_draft(conn, "not a dict", LIMITS)
    with pytest.raises(ValidationError):
        drafts.put_draft(conn, {"subject": "s", "body": "b"}, LIMITS)
    with pytest.raises(NotFoundError):
        put(conn, 999)


def test_put_refuses_ineligible_and_duplicates(conn: sqlite3.Connection) -> None:
    bad = add_lead(conn, 1, no_solicit_text="営業お断り")
    with pytest.raises(StateError):
        put(conn, int(bad["id"]))
    lead = add_lead(conn, 2)
    put(conn, int(lead["id"]))
    with pytest.raises(StateError) as e:
        put(conn, int(lead["id"]))
    assert "draft_id" in e.value.hint
    noemail = add_lead(conn, 3, email=None, form_url="https://company3.example.jp/form")
    with pytest.raises(ValidationError):
        put(conn, int(noemail["id"]))


def test_form_char_limit(conn: sqlite3.Connection) -> None:
    lead = add_lead(conn, 1, email=None, form_url="https://company1.example.jp/form")
    reserve = drafts.form_footer_length(conn)
    conn.execute(
        "INSERT INTO form_maps(lead_id, fields_json, char_limit, checked_at)"
        " VALUES (?, '{}', ?, 't')",
        (lead["id"], 10 + reserve),
    )
    with pytest.raises(ValidationError):
        put(conn, int(lead["id"]), channel="form", body="あ" * 11)
    assert put(conn, int(lead["id"]), channel="form", body="あ" * 10)["channel"] == "form"


def test_redo_flow(conn: sqlite3.Connection) -> None:
    lead = add_lead(conn, 1)
    d = put(conn, int(lead["id"]))
    with pytest.raises(ValidationError):
        drafts.request_redo(conn, int(d["id"]), " ")
    r = drafts.request_redo(conn, int(d["id"]), "もっと短く")
    assert r["status"] == "redo_requested" and r["redo_comment"] == "もっと短く"
    listed = drafts.list_drafts(conn, status="redo_requested")
    assert [x["id"] for x in listed] == [d["id"]] and listed[0]["company"] == "株式会社テスト1"
    new = drafts.put_draft(
        conn, {"draft_id": d["id"], "subject": "新件名", "body": "新本文"}, LIMITS
    )
    assert new["status"] == "draft" and new["body_ai"] == "新本文"
    # 人が触っていない承認待ちは、点検の指摘を受けて AI が書き直せる
    again = drafts.put_draft(conn, {"draft_id": d["id"], "subject": "s", "body": "b"}, LIMITS)
    assert again["status"] == "draft" and again["body_final"] == "b"
    # 人が直したもの・承認したものは、AI が書き直せない
    drafts.edit(conn, int(d["id"]), "s", "人が直した", LIMITS)
    with pytest.raises(StateError):
        drafts.put_draft(conn, {"draft_id": d["id"], "subject": "s", "body": "c"}, LIMITS)
    other = put(conn, int(add_lead(conn, 2)["id"]))
    drafts.approve(conn, int(other["id"]))
    with pytest.raises(StateError):
        drafts.put_draft(conn, {"draft_id": other["id"], "subject": "s", "body": "c"}, LIMITS)


def test_approve_reject(conn: sqlite3.Connection) -> None:
    lead = add_lead(conn, 1)
    d = put(conn, int(lead["id"]))
    assert drafts.approve(conn, int(d["id"]))["status"] == "approved"
    with pytest.raises(StateError):
        drafts.approve(conn, int(d["id"]))
    assert drafts.reject(conn, int(d["id"]))["status"] == "rejected"
    with pytest.raises(StateError):
        drafts.request_redo(conn, int(d["id"]), "x")
    # 却下したら、同じリードに新しい下書きを作れる
    assert put(conn, int(lead["id"]))["status"] == "draft"
    with pytest.raises(ValidationError):
        drafts.list_drafts(conn, status="bogus")
    assert len(drafts.list_drafts(conn, channel="email")) == 2


def test_t07_editing_approved_returns_to_draft(conn: sqlite3.Connection, clock: FakeClock) -> None:
    from tests.conftest import set_sender

    set_sender(conn)
    from datetime import UTC, datetime

    from salesai import accounts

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
    lead = add_lead(conn, 1)
    d = put(conn, int(lead["id"]))
    drafts.approve(conn, int(d["id"]))
    e = drafts.edit(conn, int(d["id"]), "人が直した件名", "人が直した本文", LIMITS)
    assert e["status"] == "draft"
    assert e["body_final"] == "人が直した本文" and e["body_ai"] == "本文"  # 両方残る
    report = sender.run(conn, dry_run=True, clock=clock, sleep=clock.sleep)
    assert report.items == []  # 再承認まで送られない
    drafts.approve(conn, int(d["id"]))
    report = sender.run(conn, dry_run=True, clock=clock, sleep=clock.sleep)
    assert [i.result for i in report.items] == ["sent"]
    with pytest.raises(StateError):
        drafts.edit(conn, int(d["id"]), "s", "b", LIMITS)  # 送信済みは編集できない


def test_transition_table_matches_spec() -> None:
    t = drafts.TRANSITIONS
    assert t[("draft", "approve")] == "approved"
    assert t[("draft", "reject")] == "rejected"
    assert t[("draft", "redo")] == "redo_requested"
    assert t[("redo_requested", "rewrite")] == "draft"
    assert t[("approved", "edit")] == "draft"
    assert t[("approved", "start_send")] == "sending"
    assert t[("sending", "succeed")] == "sent"
    assert t[("sending", "fail")] == "failed"
    _ = rules  # 送信可否は rules 側で判定する


def test_crlf_from_browser_is_normalized(conn: sqlite3.Connection) -> None:
    lead = add_lead(conn, 1)
    d = put(conn, int(lead["id"]), body="一行目\n二行目")
    e = drafts.edit(conn, int(d["id"]), "件名", "一行目\r\n二行目\r\n", LIMITS)
    assert e["body_final"] == "一行目\n二行目" == e["body_ai"]


def test_leftover_placeholders_are_not_saved(conn: sqlite3.Connection) -> None:
    """型の差し込み項目が残った下書きは保存しない（人がそのまま承認して送らないように）。"""
    add_lead(conn, 1)
    with pytest.raises(ValidationError) as e:
        drafts.put_draft(
            conn,
            {"lead_id": 1, "subject": "件名", "body": "{{sender_company}}の{{sender_name}}です"},
            LIMITS,
        )
    assert "{{sender_company}}・{{sender_name}}" in e.value.hint
    with pytest.raises(ValidationError):
        drafts.put_draft(conn, {"lead_id": 1, "subject": "{{company}}様へ", "body": "本文"}, LIMITS)
    assert drafts.put_draft(conn, {"lead_id": 1, "subject": "件名", "body": "本文{です}"}, LIMITS)
