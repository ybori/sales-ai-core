"""salesai send の結合テスト（イシュー #10、#11）。ダミーの SMTP に対して送る。"""

from __future__ import annotations

import itertools
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest

from salesai import accounts, drafts, leads, rules, sender, settings
from salesai.replies import add_suppression
from tests.conftest import FakeClock, add_approved_draft, add_lead, set_sender
from tests.support.mailservers import DummySmtp

USER, PW = "me@sender.example", "app-pass"


@pytest.fixture
def smtp() -> Iterator[DummySmtp]:
    with DummySmtp(username=USER, password=PW) as s:
        yield s


def add_account(
    conn: sqlite3.Connection,
    smtp: DummySmtp,
    address: str = USER,
    clock: FakeClock | None = None,
    cap: int = 50,
) -> accounts.Account:
    acc = accounts.add_account(
        conn,
        address=address,
        password=PW,
        kind="smtp",
        host="127.0.0.1",
        port=smtp.port,
        security="plain",
        daily_cap=cap,
        now=datetime(2026, 1, 1, tzinfo=UTC),  # 慣らし期間は終わっている
    )
    return acc


@pytest.fixture
def ready(conn: sqlite3.Connection, smtp: DummySmtp) -> sqlite3.Connection:
    set_sender(conn)
    settings.set_value(conn, "min_interval_seconds", "60")
    add_account(conn, smtp)
    return conn


def run(conn: sqlite3.Connection, clock: FakeClock, **kw: object) -> sender.Report:
    return sender.run(conn, clock=clock, sleep=clock.sleep, **kw)  # type: ignore[arg-type]


def results(report: sender.Report) -> list[str]:
    return [i.result for i in report.items]


def test_sends_approved_with_footer(
    ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock
) -> None:
    d = add_approved_draft(ready, 1)
    report = run(ready, clock)
    assert results(report) == ["sent"]
    assert len(smtp.messages) == 1
    body = smtp.messages[0].message.get_content()
    assert body.startswith("本文1です。")
    assert body.endswith(
        rules.build_footer(settings.load_send_settings(ready).sender, "me@sender.example")
    )
    row = ready.execute("SELECT * FROM sends WHERE draft_id = ?", (d["id"],)).fetchone()
    # NFR-10: 時刻、送信元、ロジックバージョン、本文のハッシュ、結果
    assert row["result"] == "sent" and row["account_id"] and row["strategy_version"] == 1
    assert len(row["body_hash"]) == 64 and row["message_id"] and row["sent_at"]
    assert drafts.get_draft(ready, d["id"])["status"] == "sent"


def test_t01_unapproved_drafts_are_not_sent(
    ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock
) -> None:
    lead = add_lead(ready, 1)
    drafts.put_draft(ready, {"lead_id": lead["id"], "subject": "s", "body": "b"}, rules_limits())
    report = run(ready, clock)
    assert report.items == [] and smtp.messages == []


def rules_limits() -> object:
    from salesai import strategy

    return strategy.Limits(40, 500)


def test_t02_suppressed(ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock) -> None:
    add_approved_draft(ready, 1)
    add_approved_draft(ready, 2)
    add_suppression(ready, "info@company1.example.jp", "email", "test")
    add_suppression(ready, "company2.example.jp", "domain", "test")
    report = run(ready, clock)
    assert results(report) == ["skipped", "skipped"]
    assert all(i.reasons[0]["rule"] == "R-02" for i in report.items)
    assert smtp.messages == []
    row = ready.execute("SELECT result, error FROM sends LIMIT 1").fetchone()
    assert row["result"] == "skipped" and "R-02" in row["error"]


def test_t03_cap_then_next_day(
    ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock
) -> None:
    accounts.update_account(ready, 1, daily_cap=2)
    for n in range(1, 5):
        add_approved_draft(ready, n)
    report = run(ready, clock)
    assert results(report) == ["sent", "sent", "skipped", "skipped"]
    assert {r["rule"] for i in report.items[2:] for r in i.reasons} == {"R-04"}
    assert len(smtp.messages) == 2
    # 同じ日にもう一度実行しても0通
    assert results(run(ready, clock)) == ["skipped", "skipped"]
    assert len(smtp.messages) == 2
    # 日付が変わると戻る（翌日 10:00 JST）
    clock.now = datetime(2026, 12, 1, 1, 0, tzinfo=UTC)
    assert results(run(ready, clock)) == ["sent", "sent"]
    assert len(smtp.messages) == 4


def test_t03_cannot_raise_cap_above_hard_max(ready: sqlite3.Connection) -> None:
    from salesai.errors import ValidationError

    with pytest.raises(ValidationError):
        accounts.update_account(ready, 1, daily_cap=rules.HARD_MAX_PER_ACCOUNT + 1)
    with pytest.raises(ValidationError):
        settings.set_value(ready, "daily_cap_total", str(rules.HARD_MAX_TOTAL + 1))
    with pytest.raises(ValidationError):
        settings.set_value(ready, "min_interval_seconds", "1")


def test_total_cap(ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock) -> None:
    settings.set_value(ready, "daily_cap_total", "1")
    add_approved_draft(ready, 1)
    add_approved_draft(ready, 2)
    assert results(run(ready, clock)) == ["sent", "skipped"]


def test_multiple_accounts_share_load(
    ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock
) -> None:
    accounts.update_account(ready, 1, daily_cap=1)
    add_account(ready, smtp, address="second@sender.example", cap=1)
    smtp._creds = (None, None)  # 2つ目のアドレスでもログインできるよう認証を緩める
    for n in range(1, 4):
        add_approved_draft(ready, n)
    report = run(ready, clock, password_lookup=lambda a: "")
    assert results(report) == ["sent", "sent", "skipped"]
    assert {i.account for i in report.items[:2]} == {USER, "second@sender.example"}


def test_t05_no_sender_info(conn: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock) -> None:
    add_account(conn, smtp)
    add_approved_draft(conn, 1)
    report = run(conn, clock)
    assert results(report) == ["skipped"] and report.items[0].reasons[0]["rule"] == "R-06"
    assert smtp.messages == []


def test_t06_not_eligible_and_same_domain(
    ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock
) -> None:
    d = add_approved_draft(ready, 1)
    leads.exclude_lead(ready, d["lead_id"], "テスト")
    add_approved_draft(ready, 2)
    # 別のリードだが、メールアドレスが送信済みのドメイン
    add_approved_draft(ready, 3, email="sales@company2.example.jp")
    report = run(ready, clock)
    assert results(report) == ["skipped", "sent", "skipped"]
    assert report.items[0].reasons[0]["rule"] == "R-03"
    assert report.items[2].reasons[0]["rule"] == "R-07"
    assert len(smtp.messages) == 1


def test_t17_window_and_interval(
    ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock
) -> None:
    add_approved_draft(ready, 1)
    clock.now = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)  # 21:00 JST
    report = run(ready, clock)
    assert results(report) == ["skipped"] and report.items[0].reasons[0]["rule"] == "R-05"
    assert smtp.messages == []
    # 時間帯に入れば、前回 skipped の下書きも送れる
    clock.now = datetime(2026, 12, 1, 1, 0, tzinfo=UTC)
    assert results(run(ready, clock)) == ["sent"]


def test_t17_interval_is_respected_between_sends(
    ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock
) -> None:
    settings.set_value(ready, "min_interval_seconds", "300")
    for n in range(1, 4):
        add_approved_draft(ready, n)
    sent_times: list[datetime] = []
    real_finish = sender._finish

    def spy(*a: object, **kw: object) -> None:
        sent_times.append(clock.now)
        real_finish(*a, **kw)  # type: ignore[arg-type]

    sender._finish = spy  # type: ignore[assignment]
    try:
        assert results(run(ready, clock)) == ["sent"] * 3
    finally:
        sender._finish = real_finish  # type: ignore[assignment]
    gaps = [(b - a).total_seconds() for a, b in itertools.pairwise(sent_times)]
    assert all(g >= 300 for g in gaps)


def test_t17_interval_guard_without_waiting(
    ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock
) -> None:
    """待たずに続けて送ろうとしても、固定ルールが R-08 で止める。"""
    add_approved_draft(ready, 1)
    add_approved_draft(ready, 2)
    report = sender.run(ready, clock=clock, sleep=lambda s: None)
    assert results(report) == ["sent", "skipped"]
    assert report.items[1].reasons[0]["rule"] == "R-08"


def test_t20_dry_run_sends_nothing(
    ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    import smtplib

    def boom(*a: object, **kw: object) -> None:
        raise AssertionError("試験モードで SMTP に接続した")

    monkeypatch.setattr(smtplib, "SMTP", boom)
    monkeypatch.setattr(smtplib, "SMTP_SSL", boom)
    for n in range(1, 4):
        add_approved_draft(ready, n)
    report = run(ready, clock, dry_run=True)
    assert report.dry_run and results(report) == ["sent"] * 3
    assert smtp.messages == []
    rows = ready.execute("SELECT dry_run, result FROM sends").fetchall()
    assert all(r["dry_run"] == 1 and r["result"] == "sent" for r in rows)


def test_t20_test_mode_setting_forces_dry_run(
    ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock
) -> None:
    settings.set_value(ready, "test_mode", "1")
    add_approved_draft(ready, 1)
    report = run(ready, clock)
    assert report.dry_run and smtp.messages == []


def test_dry_run_records_do_not_consume_live_caps(
    ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock
) -> None:
    accounts.update_account(ready, 1, daily_cap=1)
    add_approved_draft(ready, 1)
    run(ready, clock, dry_run=True)
    add_approved_draft(ready, 2)
    assert results(run(ready, clock)) == ["sent"]


def test_preview_changes_nothing(
    ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock
) -> None:
    accounts.update_account(ready, 1, daily_cap=1)
    add_approved_draft(ready, 1)
    add_approved_draft(ready, 2)
    report = run(ready, clock, preview=True)
    assert results(report) == ["would_send", "skipped"]
    assert report.summary()["skip_reasons"] == {"R-04": 1}
    assert ready.execute("SELECT COUNT(*) FROM sends").fetchone()[0] == 0
    assert smtp.messages == []


def test_t04_crash_after_pending_is_not_resent(
    ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = add_approved_draft(ready, 1)

    class Crash(BaseException):
        pass

    def crash(*a: object, **kw: object) -> str:
        raise Crash  # SMTP の途中でプロセスが落ちたことの代わり

    original = sender.mailer.deliver
    monkeypatch.setattr(sender.mailer, "deliver", crash)
    with pytest.raises(Crash):
        run(ready, clock)
    monkeypatch.setattr(sender.mailer, "deliver", original)
    # 再実行しても送らない
    report = run(ready, clock)
    assert report.items == [] and smtp.messages == []
    pending = sender.pending_sends(ready)
    assert [p["draft_id"] for p in pending] == [d["id"]]
    # 下書きを承認し直しても、送信記録が pending なので2回目は作れない
    ready.execute("UPDATE drafts SET status = 'approved' WHERE id = ?", (d["id"],))
    report = run(ready, clock)
    assert results(report) in (["already_processed"], ["skipped"]) and smtp.messages == []
    # R-07 を外しても（送信間隔の判定と同じ材料を使わない経路でも）pending 行が二重送信を防ぐ
    row = ready.execute(
        "SELECT * FROM drafts d JOIN leads l ON l.id = d.lead_id WHERE d.id = ?", (d["id"],)
    ).fetchone()
    assert sender._claim(ready, row, 1, "info@company1.example.jp", clock(), False) is None
    # 人が「届いていない」と判断すると failed になる
    sender.resolve_pending(ready, pending[0]["id"], delivered=False)
    assert sender.pending_sends(ready) == []


def test_t04_unique_draft_in_sends(ready: sqlite3.Connection) -> None:
    d = add_approved_draft(ready, 1)
    ready.execute(
        "INSERT INTO sends(draft_id, channel, result, strategy_version, sent_at)"
        " VALUES (?, 'email', 'pending', 1, 'x')",
        (d["id"],),
    )
    with pytest.raises(sqlite3.IntegrityError):
        ready.execute(
            "INSERT INTO sends(draft_id, channel, result, strategy_version, sent_at)"
            " VALUES (?, 'email', 'pending', 1, 'x')",
            (d["id"],),
        )


def test_smtp_failure_is_recorded(
    ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock
) -> None:
    import smtplib

    class Refuse:
        def login(self, user: str, password: str) -> None:
            raise smtplib.SMTPAuthenticationError(535, b"auth failed")

        def quit(self) -> None:
            pass

    d = add_approved_draft(ready, 1)
    report = run(
        ready, clock, password_lookup=lambda a: "wrong-password", smtp_factory=lambda c: Refuse()
    )
    assert results(report) == ["failed"]
    assert "wrong-password" not in report.items[0].error
    assert drafts.get_draft(ready, d["id"])["status"] == "failed"
    row = ready.execute("SELECT result, error FROM sends").fetchone()
    assert row["result"] == "failed" and "wrong-password" not in row["error"]


def test_missing_password_fails_with_hint(
    ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock
) -> None:
    add_approved_draft(ready, 1)
    report = run(ready, clock, password_lookup=lambda a: None)
    assert results(report) == ["failed"] and "キーチェーン" in report.items[0].error


def test_unpublished_address_is_not_sent(
    ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock
) -> None:
    """公表されていることを確認できていないアドレス（古いデータなど）には送らない。"""
    add_approved_draft(ready, 1)
    ready.execute("UPDATE leads SET email_source_url = NULL")
    report = run(ready, clock)
    assert results(report) == ["skipped"]
    assert report.items[0].reasons[0]["rule"] == "R-03"
    assert smtp.messages == []


def test_r07_two_businesses_on_gmail_are_both_sent(
    ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock
) -> None:
    """別々の事業者が Gmail を使っていても、両方に送る。同じアドレスには2通目を送らない。"""
    add_approved_draft(ready, 1, email="shop.one@gmail.com")
    add_approved_draft(ready, 2, email="shop.two@gmail.com")
    report = run(ready, clock)
    assert results(report) == ["sent", "sent"]
    assert len(smtp.messages) == 2
    keys = [r[0] for r in ready.execute("SELECT recipient_domain FROM sends ORDER BY id")]
    assert keys == ["shop.one@gmail.com", "shop.two@gmail.com"]
    # 同じアドレスの別のリード（サイトのドメインは違う）には送らない
    add_approved_draft(ready, 3, email="shop.one@gmail.com")
    report = run(ready, clock)
    assert results(report) == ["skipped"] and report.items[0].reasons[0]["rule"] == "R-07"


def test_r07_reads_old_records_of_shared_domains_per_address(
    ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock
) -> None:
    """以前の記録（共有のドメインをそのまま保存していた）も、アドレス単位に読み替える。"""
    add_approved_draft(ready, 1, email="shop.one@gmail.com")
    run(ready, clock)
    ready.execute("UPDATE sends SET recipient_domain = 'gmail.com'")  # 以前の形の記録
    add_approved_draft(ready, 2, email="shop.two@gmail.com")
    add_approved_draft(ready, 3, email="shop.one@gmail.com")
    report = run(ready, clock)
    assert results(report) == ["sent", "skipped"]
    assert report.items[1].reasons[0]["rule"] == "R-07"


def test_self_test_goes_only_to_the_account_itself(
    ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock
) -> None:
    acc = accounts.list_accounts(ready)[0]
    add_approved_draft(ready, 1)  # 承認済みの営業メールがあっても、テスト送信では送らない
    out = sender.send_self_test(ready, acc.id, clock=clock, password_lookup=lambda a: PW)
    assert out["to"] == USER and out["sent_today"] == 1
    assert len(smtp.messages) == 1
    msg = smtp.messages[0]
    assert msg.rcpt_tos == [USER]
    assert msg.message["Subject"] == sender.SELF_TEST_SUBJECT
    body = msg.message.get_content()
    assert rules.BASIS_NOTE in body and "配信停止の受付先" in body  # 営業と同じ固定フッター
    assert str(msg.message["List-Unsubscribe"]).strip().startswith(f"<mailto:{USER}")
    # 送信の記録・レポートには数えない
    assert ready.execute("SELECT COUNT(*) FROM sends").fetchone()[0] == 0
    assert drafts.get_draft(ready, 1)["status"] == "approved"


def test_self_test_limits_and_errors(
    ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock
) -> None:
    from salesai.errors import SalesAIError

    acc = accounts.list_accounts(ready)[0]
    for _ in range(rules.SELF_TEST_MAX_PER_DAY):
        sender.send_self_test(ready, acc.id, clock=clock, password_lookup=lambda a: PW)
    with pytest.raises(SalesAIError) as e:
        sender.send_self_test(ready, acc.id, clock=clock, password_lookup=lambda a: PW)
    assert e.value.code == "self_test_blocked" and "1日" in e.value.hint
    assert len(smtp.messages) == rules.SELF_TEST_MAX_PER_DAY
    clock.advance(86400 + 1)  # 翌日はまた送れる
    with pytest.raises(SalesAIError) as e:
        sender.send_self_test(ready, acc.id, clock=clock, password_lookup=lambda a: None)
    assert e.value.code == "password_missing"
    with pytest.raises(SalesAIError) as e:
        sender.send_self_test(ready, acc.id, clock=clock, password_lookup=lambda a: "wrong")
    assert e.value.code == "self_test_failed" and e.value.hint


def test_self_test_needs_sender_info(conn: sqlite3.Connection, smtp: DummySmtp) -> None:
    from salesai.errors import SalesAIError

    acc = add_account(conn, smtp)
    with pytest.raises(SalesAIError) as e:
        sender.send_self_test(conn, acc.id, password_lookup=lambda a: PW)
    assert e.value.code == "self_test_blocked"
    assert "送信者情報" in e.value.hint and not smtp.messages


def test_links_to_own_site_are_tagged_only_when_sent(
    ready: sqlite3.Connection, smtp: DummySmtp, clock: FakeClock
) -> None:
    """本文の自社サイトへのリンクに、送るときだけ目印を付ける。

    署名とウェブサイトの URL、保存されている本文は変えない（FR-23）。
    """
    settings.set_value(ready, "sender_url", "https://sender.example/")
    settings.set_value(ready, "sender_signature", "事例 https://sender.example/works")
    d = add_approved_draft(ready, 1)
    ready.execute(
        "UPDATE drafts SET body_final = ? WHERE id = ?",
        ("資料は https://sender.example/doc です。他社 https://other.example.jp/", d["id"]),
    )
    run(ready, clock, password_lookup=lambda a: PW)
    body = smtp.messages[0].message.get_content()
    tag = "utm_source=salesai&utm_medium=email&utm_campaign=sales-outreach"
    assert f"https://sender.example/doc?{tag}" in body
    assert body.count("utm_source") == 1  # 署名のリンクには付けない
    assert "HP: https://sender.example/\n" in body
    assert "事例 https://sender.example/works\n" in body
    # 承認の画面に出す署名と、送った署名が同じ
    assert body.endswith(
        rules.build_footer(settings.load_send_settings(ready).sender, "me@sender.example")
    )
    assert "https://other.example.jp/" in body and f"other.example.jp/?{tag}" not in body
    assert "utm_" not in drafts.get_draft(ready, d["id"])["body_final"]
    assert sender.tracked_domains(ready) == ("sender.example",)
    settings.set_value(ready, "tracked_domains", "https://www.shop.example.jp/")
    assert sender.tracked_domains(ready) == ("shop.example.jp",)
    settings.set_value(ready, "link_tracking", "0")
    assert sender.tracked_domains(ready) == ()


def test_link_settings_are_validated(conn: sqlite3.Connection) -> None:
    from salesai.errors import ValidationError

    assert settings.validate("tracked_domains", "www.A.example.jp b.example.jp") == (
        "a.example.jp, b.example.jp"
    )
    with pytest.raises(ValidationError):
        settings.validate("tracked_domains", "bad domain!")
    with pytest.raises(ValidationError):
        settings.validate("link_tracking", "yes")
