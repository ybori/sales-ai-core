"""届き方の見張り（#6）。

A：送信アドレス側の問題で断られたら、そのアドレスはその日は止める。宛先だけの問題なら停止リストへ。
B：届かなかった割合が高ければ注意し、もっと高ければ止める（人が再開するまで）。
E：テスト送信で届いたメールの、SPF・DKIM・DMARC の判定と、届いた場所を読む。
"""

from __future__ import annotations

import smtplib
import sqlite3
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any

import pytest
from fastapi.testclient import TestClient

from salesai import accounts, deliverability, mailer, rules, sender
from salesai.clock import iso
from salesai.errors import SalesAIError
from salesai.paths import Paths
from salesai.web import server
from tests.conftest import FakeClock, add_approved_draft, set_sender

USER = "me@sender.example"


class FakeSmtp:
    """send_message で、決めた例外を順に投げる（None なら送れたことにする）。"""

    def __init__(self, failures: list[BaseException | None]) -> None:
        self.failures = failures
        self.sent = 0

    def __call__(self, config: mailer.SmtpConfig) -> FakeSmtp:
        return self

    def login(self, user: str, password: str) -> None:
        pass

    def send_message(self, msg: EmailMessage) -> None:
        exc = self.failures.pop(0) if self.failures else None
        if exc is not None:
            raise exc
        self.sent += 1

    def quit(self) -> None:
        pass


@pytest.fixture
def ready(conn: sqlite3.Connection) -> sqlite3.Connection:
    set_sender(conn)
    accounts.add_account(
        conn,
        address=USER,
        password="pw",
        kind="smtp",
        host="127.0.0.1",
        port=2525,
        security="plain",
        imap_host="127.0.0.1",
        imap_port=1143,
        imap_security="plain",
        now=datetime(2026, 1, 1, tzinfo=UTC),
    )
    return conn


def run(conn: sqlite3.Connection, clock: FakeClock, smtp: FakeSmtp) -> sender.Report:
    return sender.run(
        conn,
        clock=clock,
        sleep=clock.sleep,
        password_lookup=lambda a: "pw",
        smtp_factory=smtp,
    )


def account(conn: sqlite3.Connection) -> accounts.Account:
    return accounts.list_accounts(conn)[0]


# ---- 分け方 -------------------------------------------------------------------------------


def test_failures_are_sorted_and_addresses_are_hidden() -> None:
    unknown = smtplib.SMTPRecipientsRefused({"a@b.jp": (550, b"5.1.1 <a@b.jp> user unknown")})
    assert mailer.failure_kind(unknown) == "recipient"
    assert "a@b.jp" not in mailer.describe_failure(unknown)
    spam = smtplib.SMTPRecipientsRefused({"a@b.jp": (550, b"5.7.1 rejected as spam")})
    assert mailer.failure_kind(spam) == "account"
    later = smtplib.SMTPRecipientsRefused({"a@b.jp": (451, b"try again later")})
    assert mailer.failure_kind(later) == "account"
    quota = smtplib.SMTPDataError(550, b"5.4.5 Daily user sending limit exceeded")
    assert mailer.failure_kind(quota) == "account"
    assert "5.4.5" in mailer.describe_failure(quota)
    assert mailer.failure_kind(smtplib.SMTPAuthenticationError(535, b"bad")) == "account"
    assert mailer.failure_kind(smtplib.SMTPServerDisconnected("gone")) == "connection"
    assert mailer.failure_kind(TimeoutError()) == "connection"
    assert mailer.failure_kind(ValueError("x")) == "other"
    assert mailer.describe_failure(ValueError("to x@y.jp")) == "ValueError: to （アドレス）"


# ---- A：断られたら止める ---------------------------------------------------------------------


def test_account_refusal_stops_the_address_for_the_day(
    ready: sqlite3.Connection, clock: FakeClock
) -> None:
    add_approved_draft(ready, 1)
    add_approved_draft(ready, 2)
    smtp = FakeSmtp([smtplib.SMTPDataError(550, b"5.4.5 Daily user sending limit exceeded")])
    report = run(ready, clock, smtp)
    # 1通目で断られたら、2通目は送ろうとしない（断られ続けて、アカウントが止められないように）
    assert [i.result for i in report.items] == ["failed", "skipped"]
    assert smtp.sent == 0
    acc = account(ready)
    assert acc.paused_at(clock()) and "5.4.5" in acc.paused_reason
    assert acc.paused_until is not None and acc.paused_until > clock()
    # 次の日には、自動で再開する
    clock.advance(24 * 3600)
    report = run(ready, clock, smtp)
    assert [i.result for i in report.items] == ["sent"] and smtp.sent == 1


def test_recipient_refusal_suppresses_only_that_address(
    ready: sqlite3.Connection, clock: FakeClock
) -> None:
    add_approved_draft(ready, 1)
    add_approved_draft(ready, 2)
    unknown = smtplib.SMTPRecipientsRefused({"x": (550, b"5.1.1 user unknown")})
    smtp = FakeSmtp([unknown])
    report = run(ready, clock, smtp)
    assert [i.result for i in report.items] == ["failed", "sent"]
    assert report.items[0].error.startswith(deliverability.RECIPIENT_REFUSED)
    supp = ready.execute("SELECT value, reason FROM suppressions").fetchall()
    assert [(r["value"], r["reason"]) for r in supp] == [("info@company1.example.jp", "不達")]
    assert not account(ready).paused_at(clock())
    assert deliverability.bounce_stats(ready, account(ready)) == (2, 1)


def test_connection_error_skips_the_address_only_for_this_run(
    ready: sqlite3.Connection, clock: FakeClock
) -> None:
    add_approved_draft(ready, 1)
    add_approved_draft(ready, 2)
    report = run(ready, clock, FakeSmtp([ConnectionRefusedError()]))
    assert [i.result for i in report.items] == ["failed", "skipped"]
    assert not account(ready).paused_at(clock())


# ---- B：届かなかった割合 ---------------------------------------------------------------------


def _sends(
    conn: sqlite3.Connection, n: int, bounced: int, start: datetime, first: int = 1000
) -> None:
    """n 通を送った記録と、そのうち bounced 通の不達の通知を足す。"""
    acc = account(conn)
    for i in range(n):
        d = add_approved_draft(conn, first + i)
        cur = conn.execute(
            "INSERT INTO sends(draft_id, account_id, channel, result, strategy_version, sent_at)"
            " VALUES (?, ?, 'email', 'sent', 1, ?)",
            (d["id"], acc.id, iso(start + timedelta(minutes=i))),
        )
        if i < bounced:
            conn.execute(
                "INSERT INTO replies(send_id, account_id, imap_uid, kind, received_at)"
                " VALUES (?, ?, ?, 'bounce', ?)",
                (cur.lastrowid, acc.id, str(first + i), iso(start)),
            )


def test_high_bounce_rate_warns_then_stops_until_resumed(
    ready: sqlite3.Connection, clock: FakeClock
) -> None:
    start = clock() - timedelta(days=3)
    _sends(ready, 40, 2, start)
    h = deliverability.check_health(ready, account(ready).id, clock())
    assert h["verdict"] == "warn" and not account(ready).paused_at(clock())
    _sends(ready, 1, 1, start + timedelta(hours=2), first=2000)
    h = deliverability.check_health(ready, account(ready).id, clock())
    assert h["verdict"] == "stop"
    acc = account(ready)
    assert acc.paused_at(clock() + timedelta(days=30)), "人が再開するまで止める"
    assert "41 通のうち 3 通" in acc.paused_reason
    # 止めているアドレスからは送らない
    add_approved_draft(ready, 1)
    smtp = FakeSmtp([])
    report = run(ready, clock, smtp)
    assert {i.result for i in report.items} == {"skipped"} and smtp.sent == 0
    # 再開すると、ここから数え直す
    acc = accounts.resume(ready, acc.id, now=clock())
    assert not acc.paused_at(clock()) and deliverability.bounce_stats(ready, acc) == (0, 0)


def test_settings_screen_shows_pause_and_only_people_resume(
    home: Paths, ready: sqlite3.Connection, clock: FakeClock
) -> None:
    accounts.pause(ready, account(ready).id, "テストの理由", until=None, now=clock())
    client = TestClient(
        server.create_app(home, token="t", clock=clock), base_url="http://127.0.0.1"
    )
    page = client.get("/settings").text
    assert "止めています" in page and "テストの理由" in page and "再開する" in page
    assert "からの送信を止めています" in client.get("/home").text
    r = client.post(
        f"/settings/account/{account(ready).id}",
        data={"csrf_token": "t", "action": "resume"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and not account(ready).paused_at(clock())
    assert "からの送信を止めています" not in client.get("/home").text


def test_ai_has_no_command_to_resume() -> None:
    from salesai import cli

    parser = cli.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["account", "resume", "--id", "1"])


# ---- E：送信ドメインの認証 -------------------------------------------------------------------


class FakeImap:
    """受信トレイと迷惑メールのフォルダに、決めたメールを置いたふりをする。"""

    def __init__(self, boxes: dict[str, dict[str, bytes]]) -> None:
        self.boxes = boxes
        self.current = ""

    def __call__(self, config: Any) -> FakeImap:
        return self

    def login(self, user: str, password: str) -> tuple[str, list[bytes]]:
        return "OK", [b""]

    def list(self) -> tuple[str, list[bytes]]:
        return "OK", [
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\HasNoChildren \\Junk) "/" "[Gmail]/Spam"',
        ]

    def select(self, mailbox: str, readonly: bool = False) -> tuple[str, list[bytes]]:
        self.current = mailbox.strip('"')
        return ("OK", [b"1"]) if self.current in self.boxes else ("NO", [b""])

    def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
        box = self.boxes.get(self.current, {})
        if command == "SEARCH":
            return "OK", [b"7" if args[-1] in box else b""]
        return "OK", [(b"7 (BODY[HEADER] {1}", next(iter(box.values()))), b")"]

    def logout(self) -> None:
        pass


def _headers(message_id: str, results: str) -> bytes:
    return (
        f"Message-ID: {message_id}\r\nAuthentication-Results: mx.example; {results}\r\n"
        "Subject: test\r\n\r\n"
    ).encode()


def test_auth_check_reads_the_test_mail(ready: sqlite3.Connection, clock: FakeClock) -> None:
    acc = account(ready)
    with pytest.raises(SalesAIError) as e:
        deliverability.check_auth(ready, acc.id, password_lookup=lambda a: "pw")
    assert e.value.code == "self_test_missing"

    smtp = FakeSmtp([])
    out = sender.send_self_test(
        ready, acc.id, clock=clock, password_lookup=lambda a: "pw", smtp_factory=smtp
    )
    mid = out["message_id"]
    good = FakeImap({"INBOX": {mid: _headers(mid, "spf=pass dkim=pass header.d=x dmarc=pass")}})
    got = deliverability.check_auth(ready, acc.id, password_lookup=lambda a: "pw", factory=good)
    assert got["found"] and got["folder"] == "inbox" and got["advice"] == {}
    assert got["results"] == {"spf": "pass", "dkim": "pass", "dmarc": "pass"}

    junk = FakeImap({"INBOX": {}, "[Gmail]/Spam": {mid: _headers(mid, "spf=softfail dkim=none")}})
    got = deliverability.check_auth(ready, acc.id, password_lookup=lambda a: "pw", factory=junk)
    assert got["folder"] == "junk"
    assert got["results"] == {"spf": "softfail", "dkim": "none", "dmarc": "unknown"}
    assert set(got["advice"]) == {"spf", "dkim", "dmarc"}

    missing = FakeImap({"INBOX": {}})
    got = deliverability.check_auth(ready, acc.id, password_lookup=lambda a: "pw", factory=missing)
    assert got == {"found": False}

    with pytest.raises(SalesAIError) as e:
        deliverability.check_auth(ready, acc.id, password_lookup=lambda a: None, factory=good)
    assert e.value.code == "password_missing"


def test_auth_check_screen(
    home: Paths, ready: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = TestClient(server.create_app(home, token="t"), base_url="http://127.0.0.1")
    url = f"/settings/account/{account(ready).id}/auth_check"
    headers = {"X-CSRF-Token": "t"}
    assert "まだテストメールを送っていません" in client.post(url, headers=headers).text

    def fake(results: dict[str, str], folder: str = "inbox") -> None:
        monkeypatch.setattr(
            deliverability,
            "check_auth",
            lambda conn, aid: {
                "found": True,
                "folder": folder,
                "results": results,
                "advice": {
                    k: deliverability.AUTH_ADVICE[k] for k, v in results.items() if v != "pass"
                },
            },
        )

    fake({"spf": "pass", "dkim": "fail", "dmarc": "unknown"}, "junk")
    page = client.post(url, headers=headers).text
    assert "迷惑メールのフォルダ" in page and "SPF（送信元の確認）: 合格" in page
    assert "DKIM（電子署名）: 不合格（fail）" in page and "_dmarc" in page
    fake({"spf": "unknown", "dkim": "unknown", "dmarc": "unknown"})
    assert "判定を付けないことがあります" in client.post(url, headers=headers).text
    monkeypatch.setattr(deliverability, "check_auth", lambda conn, aid: {"found": False})
    assert "まだ受信箱に見つかりません" in client.post(url, headers=headers).text


def test_bounce_thresholds_are_fixed_rules() -> None:
    assert rules.bounce_verdict(100, 4) == "warn" and rules.bounce_verdict(100, 5) == "stop"
