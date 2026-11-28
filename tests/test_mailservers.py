"""ダミーのメールサーバー自体のテスト（イシュー #9）。"""

from __future__ import annotations

import imaplib
import smtplib
from email.message import EmailMessage

from tests.support.mailservers import DummyImap, DummySmtp


def test_dummy_smtp_receives_and_exposes_messages() -> None:
    with DummySmtp(username="u@x.jp", password="p") as s:
        with smtplib.SMTP("127.0.0.1", s.port) as c:
            c.login("u@x.jp", "p")
            m = EmailMessage()
            m["From"], m["To"], m["Subject"] = "u@x.jp", "to@y.jp", "件名"
            m.set_content("本文")
            c.send_message(m)
    assert len(s.messages) == 1
    assert s.messages[0].rcpt_tos == ["to@y.jp"]
    assert s.messages[0].message["Subject"] == "件名"
    assert s.messages[0].message.get_content().strip() == "本文"


def test_dummy_imap_serves_delivered_mail() -> None:
    with DummyImap("u@x.jp", "p") as s:
        m = EmailMessage()
        m["Subject"] = "返信"
        m.set_content("こんにちは")
        uid = s.deliver(m)
        c = imaplib.IMAP4("127.0.0.1", s.port)
        c.login("u@x.jp", "p")
        c.select("INBOX", readonly=True)
        typ, data = c.uid("SEARCH", None, "UID 1:*")
        assert typ == "OK" and data[0].split() == [str(uid).encode()]
        typ, parts = c.uid("FETCH", str(uid), "(BODY.PEEK[])")
        assert typ == "OK" and b"Subject:" in parts[0][1]
        c.logout()


def test_dummy_imap_rejects_bad_login() -> None:
    import pytest

    with DummyImap("u@x.jp", "p") as s:
        c = imaplib.IMAP4("127.0.0.1", s.port)
        with pytest.raises(imaplib.IMAP4.error):
            c.login("u@x.jp", "wrong")
