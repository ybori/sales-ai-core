"""mailer.py の単体・結合テスト（イシュー #10）。分岐網羅率100%を目標にする。"""

from __future__ import annotations

import smtplib
from dataclasses import replace
from typing import Any

import pytest

from salesai import mailer, rules
from tests.support.mailservers import DummySmtp
from tests.test_rules import ctx


def clearance() -> rules.Clearance:
    c = rules.evaluate(ctx()).clearance
    assert c is not None
    return c


def compose(c: rules.Clearance | None = None) -> mailer.Composed:
    return mailer.compose(
        c or clearance(),
        from_addr="me@sender.example",
        from_name="テスト 山田",
        subject="件名",
        body="本文です。\n\n",
    )


def test_t05_footer_always_appended() -> None:
    c = clearance()
    composed = compose(c)
    text = composed.message.get_content()
    assert text.endswith(c.footer)
    assert text.startswith("本文です。")
    assert composed.message["To"] == "info@company.example.jp"
    assert composed.message_id.endswith("@sender.example>")
    assert len(composed.body_hash) == 64


def test_t20_dry_run_never_connects() -> None:
    def factory(config: mailer.SmtpConfig) -> smtplib.SMTP:
        raise AssertionError("試験モードで接続してはいけない")

    cfg = mailer.SmtpConfig("127.0.0.1", 1, "plain", "u", "p")
    mid = mailer.deliver(clearance(), compose(), cfg, dry_run=True, smtp_factory=factory)
    assert mid.startswith("<")


def test_requires_clearance() -> None:
    cfg = mailer.SmtpConfig("127.0.0.1", 1, "plain", "u", "p")
    with pytest.raises(PermissionError):
        mailer.deliver(object(), compose(), cfg, dry_run=True)  # type: ignore[arg-type]


def test_form_clearance_cannot_send_mail() -> None:
    from tests.test_rules import fctx

    form_clearance = rules.evaluate(fctx()).clearance
    assert form_clearance is not None
    cfg = mailer.SmtpConfig("127.0.0.1", 1, "plain", "u", "p")
    with pytest.raises(PermissionError):
        mailer.deliver(form_clearance, compose(), cfg, dry_run=True)


def test_recipient_must_match_clearance() -> None:
    composed = compose()
    del composed.message["To"]
    composed.message["To"] = "other@evil.example"
    cfg = mailer.SmtpConfig("127.0.0.1", 1, "plain", "u", "p")
    with pytest.raises(PermissionError):
        mailer.deliver(clearance(), composed, cfg, dry_run=True)


def test_footer_must_be_present() -> None:
    composed = compose()
    composed.message.set_content("フッターなし")
    cfg = mailer.SmtpConfig("127.0.0.1", 1, "plain", "u", "p")
    with pytest.raises(PermissionError):
        mailer.deliver(clearance(), composed, cfg, dry_run=True)


def test_delivers_to_dummy_smtp_with_login() -> None:
    with DummySmtp(username="me@sender.example", password="app-pass") as server:
        cfg = mailer.SmtpConfig("127.0.0.1", server.port, "plain", "me@sender.example", "app-pass")
        mid = mailer.deliver(clearance(), compose(), cfg, dry_run=False)
    assert len(server.messages) == 1
    got = server.messages[0]
    assert got.rcpt_tos == ["info@company.example.jp"]
    assert got.message["Message-ID"] == mid
    assert "配信停止" in got.message.get_content()
    assert server.logins == ["me@sender.example"]


def test_plain_without_password_skips_login() -> None:
    with DummySmtp() as server:
        cfg = mailer.SmtpConfig("127.0.0.1", server.port, "plain", "me@sender.example", "")
        mailer.deliver(clearance(), compose(), cfg, dry_run=False)
        mailer.check_connection(cfg)
    assert len(server.messages) == 1


class FakeSmtp:
    def __init__(self, fail_quit: bool = False, fail_send: bool = False) -> None:
        self.calls: list[str] = []
        self.fail_quit = fail_quit
        self.fail_send = fail_send

    def login(self, user: str, password: str) -> None:
        self.calls.append("login")

    def send_message(self, msg: Any) -> None:
        if self.fail_send:
            raise smtplib.SMTPRecipientsRefused({})
        self.calls.append("send")

    def quit(self) -> None:
        if self.fail_quit:
            raise smtplib.SMTPServerDisconnected("gone")
        self.calls.append("quit")

    def close(self) -> None:
        self.calls.append("close")


def test_quit_failure_falls_back_to_close() -> None:
    fake = FakeSmtp(fail_quit=True)
    cfg = mailer.SmtpConfig("h", 465, "ssl", "u", "p")
    mailer.deliver(clearance(), compose(), cfg, dry_run=False, smtp_factory=lambda c: fake)  # type: ignore[arg-type,return-value]
    assert fake.calls == ["login", "send", "close"]
    fake2 = FakeSmtp(fail_quit=True)
    mailer.check_connection(cfg, smtp_factory=lambda c: fake2)  # type: ignore[arg-type,return-value]
    assert fake2.calls == ["login", "close"]


def test_send_failure_still_closes() -> None:
    fake = FakeSmtp(fail_send=True)
    cfg = mailer.SmtpConfig("h", 465, "ssl", "u", "p")
    with pytest.raises(smtplib.SMTPRecipientsRefused):
        mailer.deliver(clearance(), compose(), cfg, dry_run=False, smtp_factory=lambda c: fake)  # type: ignore[arg-type,return-value]
    assert fake.calls == ["login", "quit"]


def test_connect_selects_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[tuple[str, Any]] = []

    class Ssl:
        def __init__(self, host: str, port: int, timeout: float, context: Any) -> None:
            made.append(("ssl", port))

    class Plain:
        def __init__(self, host: str, port: int, timeout: float) -> None:
            made.append(("plain", port))

        def starttls(self, context: Any) -> None:
            made.append(("starttls", None))

    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", Ssl)
    monkeypatch.setattr(mailer.smtplib, "SMTP", Plain)
    base = mailer.SmtpConfig("h", 465, "ssl", "u", "p")
    mailer._connect(base)
    mailer._connect(replace(base, port=587, security="starttls"))
    mailer._connect(replace(base, port=25, security="plain"))
    assert made == [("ssl", 465), ("plain", 587), ("starttls", None), ("plain", 25)]


def test_password_not_in_repr() -> None:
    cfg = mailer.SmtpConfig("h", 465, "ssl", "u", "secret-pass")
    assert "secret-pass" not in repr(cfg)


def test_disconnect_during_login_is_an_auth_failure() -> None:
    """Gmail は誤ったパスワードに対して接続を切る。接続テストではログインの失敗として扱う。"""

    class Dropping(FakeSmtp):
        def login(self, user: str, password: str) -> None:
            raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")

    fake = Dropping()
    cfg = mailer.SmtpConfig("h", 465, "ssl", "u", "p")
    with pytest.raises(smtplib.SMTPAuthenticationError):
        mailer.check_connection(cfg, smtp_factory=lambda c: fake)  # type: ignore[arg-type,return-value]
    assert fake.calls == ["quit"]


def test_list_unsubscribe_and_local_date() -> None:
    """配信停止の受付先を List-Unsubscribe にも入れる。日付はこの PC の時差つきで書く。"""
    c = mailer.compose(
        clearance(), from_addr="me@sender.example", from_name="山田", subject="件名", body="本文"
    )
    assert c.message["List-Unsubscribe"].startswith("<mailto:me@sender.example?subject=")
    assert "-0000" not in c.message["Date"]
