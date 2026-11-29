"""返信の取り込み（イシュー #22）。T-08、T-10。ダミーの IMAP を使う。"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from email.message import EmailMessage

import pytest

from salesai import accounts, inbox, replies, sender
from tests.conftest import FakeClock, add_approved_draft, set_sender
from tests.support.mailservers import DummyImap

USER, PW = "me@sender.example", "app-pass"


@pytest.fixture
def imap() -> Iterator[DummyImap]:
    with DummyImap(USER, PW) as s:
        yield s


@pytest.fixture
def sent(conn: sqlite3.Connection, imap: DummyImap, clock: FakeClock) -> sqlite3.Connection:
    """3社に試験モードで送った状態。"""
    set_sender(conn)
    accounts.add_account(
        conn,
        address=USER,
        password=PW,
        kind="smtp",
        host="127.0.0.1",
        port=1,
        security="plain",
        imap_host="127.0.0.1",
        imap_port=imap.port,
        imap_security="plain",
        now=datetime(2026, 1, 1, tzinfo=UTC),
    )
    for n in (1, 2, 3):
        add_approved_draft(conn, n)
    sender.run(conn, dry_run=True, clock=clock, sleep=clock.sleep)
    return conn


def message_id(conn: sqlite3.Connection, n: int) -> str:
    return str(
        conn.execute(
            "SELECT s.message_id FROM sends s JOIN drafts d ON d.id = s.draft_id"
            " JOIN leads l ON l.id = d.lead_id WHERE l.domain = ?",
            (f"company{n}.example.jp",),
        ).fetchone()[0]
    )


def reply(
    conn: sqlite3.Connection, n: int, body: str, subject: str = "Re: ご案内", **headers: str
) -> EmailMessage:
    m = EmailMessage()
    m["From"] = f"担当 <info@company{n}.example.jp>"
    m["To"] = USER
    m["Subject"] = subject
    m["Message-ID"] = f"<reply{n}@company{n}.example.jp>"
    m["In-Reply-To"] = message_id(conn, n)
    for k, v in headers.items():
        m[k.replace("_", "-")] = v
    m.set_content(body)
    return m


QUOTED_FOOTER = (
    "\n\n2026年11月30日 10:00 山田 <me@sender.example>:\n"
    "> 今後このようなご連絡が不要な場合は、本メールに「配信停止」とご返信ください。\n"
)


def test_t08_unsubscribe_reply_is_suppressed_and_skipped(
    sent: sqlite3.Connection, imap: DummyImap, clock: FakeClock
) -> None:
    imap.deliver(reply(sent, 1, "今後の配信停止をお願いします。" + QUOTED_FOOTER))
    result = replies.sync(sent)
    assert result.counts["unsubscribe"] == 1
    rows = sent.execute("SELECT value, kind FROM suppressions").fetchall()
    assert ("info@company1.example.jp", "email") in [(r["value"], r["kind"]) for r in rows]
    # 以後はスキップされる（同じアドレス宛ての別の下書きを作って確かめる）
    sent.execute("DELETE FROM replies")
    sent.execute("DELETE FROM sends")  # R-07 を外して、R-02 だけで止まることを確かめる
    sent.execute("UPDATE drafts SET status = 'approved'")
    report = sender.run(sent, dry_run=True, clock=clock, sleep=clock.sleep)
    by_domain = {i.domain: i for i in report.items}
    assert by_domain["company1.example.jp"].result == "skipped"
    assert by_domain["company1.example.jp"].reasons[0]["rule"] == "R-02"
    assert by_domain["company2.example.jp"].result == "sent"


def test_quoted_footer_alone_is_not_unsubscribe(sent: sqlite3.Connection, imap: DummyImap) -> None:
    imap.deliver(reply(sent, 1, "ぜひ詳しく聞かせてください。" + QUOTED_FOOTER))
    result = replies.sync(sent)
    assert result.counts["reply"] == 1 and result.counts["unsubscribe"] == 0
    assert sent.execute("SELECT COUNT(*) FROM suppressions").fetchone()[0] == 0
    assert result.needs_attention[0]["company"] == "株式会社テスト1"


def test_t10_bounce_and_auto_are_distinguished(sent: sqlite3.Connection, imap: DummyImap) -> None:
    bounce = EmailMessage()
    bounce["From"] = "Mail Delivery Subsystem <mailer-daemon@sender.example>"
    bounce["To"] = USER
    bounce["Subject"] = "Undelivered Mail Returned to Sender"
    bounce.set_content(
        "This is the mail system. The following address failed: info@company2.example.jp\n"
        f"Message-ID: {message_id(sent, 2)}\n"
    )
    imap.deliver(bounce)
    imap.deliver(
        reply(
            sent,
            3,
            "ただいま不在です。12/5に戻ります。",
            subject="自動返信: ご案内",
            Auto_Submitted="auto-replied",
        )
    )
    imap.deliver(reply(sent, 1, "資料をお送りください。"))
    result = replies.sync(sent)
    assert result.counts == {"reply": 1, "unsubscribe": 0, "bounce": 1, "auto": 1}
    kinds = dict(
        sent.execute(
            "SELECT l.domain, r.kind FROM replies r JOIN sends s ON s.id = r.send_id"
            " JOIN drafts d ON d.id = s.draft_id JOIN leads l ON l.id = d.lead_id"
        ).fetchall()
    )
    assert kinds == {
        "company2.example.jp": "bounce",
        "company3.example.jp": "auto",
        "company1.example.jp": "reply",
    }


def test_sync_is_incremental_and_ignores_unrelated(
    sent: sqlite3.Connection, imap: DummyImap
) -> None:
    other = EmailMessage()
    other["From"] = "news@unrelated.example"
    other["Subject"] = "ニュースレター"
    other.set_content("関係のないメール")
    imap.deliver(other)
    imap.deliver(reply(sent, 1, "検討します"))
    first = replies.sync(sent)
    assert first.fetched == 2 and first.counts["reply"] == 1
    second = replies.sync(sent)
    assert second.fetched == 0
    assert sent.execute("SELECT COUNT(*) FROM replies").fetchone()[0] == 1


def test_sync_errors_are_reported(sent: sqlite3.Connection, imap: DummyImap) -> None:
    result = replies.sync(sent, password_lookup=lambda a: "wrong")
    assert result.errors and "wrong" not in result.errors[0]
    result = replies.sync(sent, password_lookup=lambda a: None)
    assert "キーチェーン" in result.errors[0]


@pytest.mark.parametrize(
    ("subject", "headers", "body", "kind"),
    [
        ("Re: ご案内", {}, "配信停止", "unsubscribe"),
        ("配信停止", {}, "", "unsubscribe"),
        ("Re: ご案内", {}, "今後は不要です", "unsubscribe"),
        ("Out of Office: ご案内", {}, "不在", "auto"),
        ("Re: ご案内", {"Precedence": "auto_reply"}, "x", "auto"),
        ("Re: ご案内", {"X-Autoreply": "yes"}, "x", "auto"),
        ("Delivery Status Notification (Failure)", {}, "x", "bounce"),
        ("Re: ご案内", {}, "ありがとうございます\n-----Original Message-----\n配信停止", "reply"),
    ],
)
def test_classify(subject: str, headers: dict[str, str], body: str, kind: str) -> None:
    m = EmailMessage()
    m["From"] = "a@b.example"
    m["Subject"] = subject
    for k, v in headers.items():
        m[k] = v
    m.set_content(body)
    assert inbox.classify(m) == kind


def test_multipart_report_is_bounce() -> None:
    m = EmailMessage()
    m["From"] = "x@y.example"
    m["Subject"] = "通知"
    m.set_content("x")
    m.add_attachment("Status: 5.1.1", subtype="delivery-status")
    m.replace_header("Content-Type", 'multipart/report; report-type="delivery-status"')
    assert inbox.classify(m) == "bounce"


def test_html_reply() -> None:
    m = EmailMessage()
    m["From"] = "a@b.example"
    m["Subject"] = "Re: x"
    m.set_content("<p>配信停止してください</p>", subtype="html")
    assert inbox.classify(m) == "unsubscribe"
    assert "配信停止" in inbox.snippet(m)


def test_check_connection(imap: DummyImap) -> None:
    inbox.check_connection(inbox.ImapConfig("127.0.0.1", imap.port, "plain", USER, PW))


def test_first_sync_reads_only_since_first_send(conn: sqlite3.Connection) -> None:
    """初めての返信の確認で、受信箱の全部を読まない（最初に送った日の前日から）。送る前は読まない。"""
    from salesai import accounts, inbox

    acc = accounts.add_account(
        conn,
        address="me@example.jp",
        password="pw",
        host="smtp.example.jp",
        port=587,
        security="starttls",
        imap_host="imap.example.jp",
        imap_port=993,
    )
    searches: list[str] = []

    class Client:
        def login(self, u: str, p: str) -> None: ...
        def select(self, box: str, readonly: bool = False) -> None: ...
        def logout(self) -> None: ...
        def uid(self, cmd: str, *args: str) -> tuple[str, list[bytes]]:
            if cmd == "SEARCH":
                searches.append(args[-1])
                return "OK", [b" ".join(str(u).encode() for u in range(1, 1201))]
            return "OK", [(b"1", b"Subject: x\\r\\n\\r\\nhello")]  # type: ignore[list-item]

    def factory(config: inbox.ImapConfig) -> Client:
        return Client()

    replies.sync(conn, factory=factory, password_lookup=lambda a: "pw")  # type: ignore[arg-type]
    assert searches == []  # まだ送っていないので、受信箱を読まない
    from .conftest import add_approved_draft

    d = add_approved_draft(conn, 1)
    conn.execute(
        "INSERT INTO sends(draft_id, account_id, channel, result, strategy_version, dry_run,"
        " sent_at) VALUES (?, ?, 'email', 'sent', 1, 0, '2026-11-29T13:16:33+00:00')",
        (d["id"], acc.id),
    )
    result = replies.sync(conn, factory=factory, password_lookup=lambda a: "pw")  # type: ignore[arg-type]
    assert searches == ["SINCE 28-Nov-2026"]
    assert result.fetched == inbox.MAX_FETCH  # 多すぎるときは新しい順に上限まで
    replies.sync(conn, factory=factory, password_lookup=lambda a: "pw")  # type: ignore[arg-type]
    assert searches[-1] == "UID 1201:*"  # 2回目からは続きから
