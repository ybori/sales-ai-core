"""送信アドレスの設定の自動入力（メールサービスの判別）。MX は差し替えて、外部へ問い合わせない。"""

from __future__ import annotations

import pytest

from salesai import mailsetup


def fake_mx(table: dict[str, list[str]]) -> mailsetup.MxLookup:
    def lookup(domain: str) -> list[str]:
        return table.get(domain, [])

    return lookup


def no_mx(domain: str) -> list[str]:
    raise AssertionError("フリーメールでは MX を引かない")


@pytest.mark.parametrize(
    ("address", "provider", "host"),
    [
        ("me@gmail.com", "gmail", "smtp.gmail.com"),
        ("Me@GoogleMail.com ", "gmail", "smtp.gmail.com"),
        ("me@yahoo.co.jp", "yahoo_jp", "smtp.mail.yahoo.co.jp"),
        ("me@icloud.com", "icloud", "smtp.mail.me.com"),
        ("me@outlook.jp", "microsoft", "smtp.office365.com"),
    ],
)
def test_freemail_without_dns(address: str, provider: str, host: str) -> None:
    p = mailsetup.detect(address, mx_lookup=no_mx)
    assert p is not None and p.provider == provider and p.host == host


@pytest.mark.parametrize(
    ("mx", "provider", "supported"),
    [
        (["aspmx.l.google.com", "alt1.aspmx.l.google.com"], "google_workspace", True),
        (["smtp.google.com"], "google_workspace", True),
        (["example-jp.mail.protection.outlook.com"], "microsoft", False),
        (["mx.zoho.jp"], "zoho_jp", True),
        (["mx.zoho.com"], "zoho", True),
        (["mx01.mail.icloud.com"], "icloud", True),
        (["route1.mx.cloudflare.net", "route2.mx.cloudflare.net"], "cloudflare_routing", False),
    ],
)
def test_custom_domain_by_mx(mx: list[str], provider: str, supported: bool) -> None:
    p = mailsetup.detect("sales@example.jp", mx_lookup=fake_mx({"example.jp": mx}))
    assert p is not None
    assert (p.provider, p.supported, p.guessed) == (provider, supported, False)


def test_workspace_uses_gmail_settings_and_app_password_hint() -> None:
    p = mailsetup.detect("a@example.jp", mx_lookup=fake_mx({"example.jp": ["smtp.google.com"]}))
    assert p is not None and p.kind == "gmail"
    assert (p.host, p.port, p.security, p.imap_host) == (
        "smtp.gmail.com",
        465,
        "ssl",
        "imap.gmail.com",
    )
    assert "アプリパスワード" in p.login_hint and p.login_help_url.startswith("https://")


def test_unknown_service_is_guessed_from_mx() -> None:
    p = mailsetup.detect("a@example.jp", mx_lookup=fake_mx({"example.jp": ["mail.example.jp"]}))
    assert p is not None and p.guessed and p.supported
    assert (p.host, p.port, p.security, p.imap_host, p.imap_port) == (
        "mail.example.jp",
        587,
        "starttls",
        "mail.example.jp",
        993,
    )


@pytest.mark.parametrize("address", ["", "no-at-mark", "a@", "a@localhost", "a@nomx.example"])
def test_not_detected(address: str) -> None:
    assert mailsetup.detect(address, mx_lookup=fake_mx({})) is None


def test_lookup_mx_sorts_by_preference_and_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    import dns.exception
    import dns.resolver

    class Rec:
        def __init__(self, pref: int, host: str) -> None:
            self.preference = pref
            self.exchange = host

    monkeypatch.setattr(
        dns.resolver,
        "resolve",
        lambda *a, **k: [Rec(30, "B.example.jp."), Rec(10, "a.example.jp.")],
    )
    assert mailsetup.lookup_mx("example.jp") == ["a.example.jp", "b.example.jp"]

    def fail(*a: object, **k: object) -> object:
        raise dns.exception.Timeout()

    monkeypatch.setattr(dns.resolver, "resolve", fail)
    assert mailsetup.lookup_mx("example.jp") == []


ALL = [
    mailsetup.GMAIL,
    mailsetup.GOOGLE_WORKSPACE,
    mailsetup.YAHOO_JP,
    mailsetup.ICLOUD,
    mailsetup.ZOHO_JP,
    mailsetup.ZOHO,
    mailsetup.MICROSOFT,
    mailsetup.CLOUDFLARE_ROUTING,
]


@pytest.mark.parametrize("preset", ALL, ids=lambda p: p.provider)
def test_every_service_has_steps(preset: mailsetup.Preset) -> None:
    """どのサービスでも、画面に「次にすること」が出る（止まらない）。"""
    assert preset.steps
    if preset.supported:
        assert preset.steps[-1] == mailsetup._FINISH  # 最後は接続テストと登録
        assert preset.troubles_for(mailsetup.AUTH)  # ログインを断られたときの対処がある
    for item in (*preset.steps, *preset.troubles):
        assert not item.url or item.url.startswith("https://")


def test_personal_addresses_get_a_note() -> None:
    gmail = mailsetup.GMAIL.to_dict()
    assert gmail["personal"] and gmail["personal_note"] == mailsetup.PERSONAL_NOTE
    work = mailsetup.GOOGLE_WORKSPACE.to_dict()
    assert not work["personal"] and "personal_note" not in work
    assert all("zoho.com" in st.url for st in mailsetup.ZOHO.steps if st.url)


def test_unknown_service_still_has_a_guide() -> None:
    guide = mailsetup.unknown_guide()
    assert guide["found"] is False and len(guide["steps"]) == len(mailsetup.OTHER_STEPS)
    p = mailsetup.detect("a@example.jp", mx_lookup=fake_mx({"example.jp": ["mail.example.jp"]}))
    assert p is not None and p.steps == mailsetup.OTHER_STEPS


def test_troubles_after_test() -> None:
    from salesai.connectivity import AUTH_FAILED

    auth = f"{AUTH_FAILED}。…"
    ws = mailsetup.GOOGLE_WORKSPACE
    assert [t.when for t in mailsetup.troubles_after_test(ws, False, auth, False)] == ["auth"]
    assert [t.when for t in mailsetup.troubles_after_test(ws, True, "ok", False)] == ["imap"]
    assert mailsetup.troubles_after_test(ws, True, "ok", True) == []
    assert mailsetup.troubles_after_test(ws, True, "ok", None) == []
    assert mailsetup.troubles_after_test(ws, False, "サーバーが見つかりません", None) == []
    other = mailsetup.troubles_after_test(None, False, auth, None)
    assert other and other[0] in mailsetup.OTHER_TROUBLES
