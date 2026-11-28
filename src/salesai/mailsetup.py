"""送信アドレスの設定の自動入力（メールサービスの判別）。

メールアドレスのドメインから、使っているメールサービスを判別し、
SMTP / IMAP のホスト・ポート・暗号化と、パスワードの案内を返す。判別の順序:

1. よく使われるフリーメールのドメイン（gmail.com、yahoo.co.jp など）
2. 独自ドメインは MX レコードを OS の DNS で引き、MX のホスト名から判別する
   （Google Workspace、Microsoft 365、Zoho、iCloud、Cloudflare のメール転送など）
3. どれにも当たらなければ、MX のホストを SMTP / IMAP のホストとして「推測」で返す

外部への通信は、MX を引く DNS の問い合わせだけ（SMTP のホスト名を引くときと同じ OS の DNS を使う）。
dns（dnspython）を読み込めるのはこのモジュールだけ（scripts/check_policy.py）。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from typing import Any

#: MX を引くときの待ち時間（秒）。画面の入力中に呼ぶので短くする
DNS_TIMEOUT = 3.0


@dataclass(frozen=True)
class Preset:
    """メールサービスごとの設定と案内。"""

    provider: str
    label: str
    #: 管理画面の「種類」（gmail / smtp）
    kind: str
    host: str
    port: int
    security: str
    imap_host: str
    imap_port: int
    #: パスワード欄の案内（何を入れるか）
    login_hint: str
    #: アプリパスワードなどを作るページ（あれば）
    login_help_url: str = ""
    #: 注意（使えない・制限がある場合）
    warning: str = ""
    #: このツールで送受信に使えるか
    supported: bool = True
    #: MX からの推測で埋めた値か（確かではない）
    guessed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_GOOGLE_HINT = (
    "Google アカウントのパスワードではなく「アプリパスワード」（16文字）を入れてください。"
    "2段階認証をオンにすると作れます"
)
_GOOGLE_URL = "https://myaccount.google.com/apppasswords"

GMAIL = Preset(
    provider="gmail",
    label="Gmail",
    kind="gmail",
    host="smtp.gmail.com",
    port=465,
    security="ssl",
    imap_host="imap.gmail.com",
    imap_port=993,
    login_hint=_GOOGLE_HINT,
    login_help_url=_GOOGLE_URL,
)
GOOGLE_WORKSPACE = replace(
    GMAIL,
    provider="google_workspace",
    label="Google Workspace（独自ドメインの Gmail）",
    warning="会社の管理者が、アプリパスワードや IMAP を禁止していると接続できません",
)
YAHOO_JP = Preset(
    provider="yahoo_jp",
    label="Yahoo!メール",
    kind="smtp",
    host="smtp.mail.yahoo.co.jp",
    port=465,
    security="ssl",
    imap_host="imap.mail.yahoo.co.jp",
    imap_port=993,
    login_hint="Yahoo! JAPAN ID のパスワードを入れてください。"
    "Yahoo!メールの設定で、IMAP / SMTP のアクセスを「有効」にしておく必要があります",
)
ICLOUD = Preset(
    provider="icloud",
    label="iCloud メール",
    kind="smtp",
    host="smtp.mail.me.com",
    port=587,
    security="starttls",
    imap_host="imap.mail.me.com",
    imap_port=993,
    login_hint="Apple アカウントのパスワードではなく「App 用パスワード」を入れてください",
    login_help_url="https://account.apple.com/account/manage",
)
ZOHO_JP = Preset(
    provider="zoho_jp",
    label="Zoho Mail（日本）",
    kind="smtp",
    host="smtp.zoho.jp",
    port=465,
    security="ssl",
    imap_host="imap.zoho.jp",
    imap_port=993,
    login_hint=(
        "Zoho のパスワード、または2段階認証をオンにしている場合は"
        "「アプリ専用パスワード」を入れてください"
    ),
    warning="Zoho Mail の設定で IMAP アクセスをオンにしておく必要があります",
)
ZOHO = replace(
    ZOHO_JP,
    provider="zoho",
    label="Zoho Mail",
    host="smtp.zoho.com",
    imap_host="imap.zoho.com",
)
MICROSOFT = Preset(
    provider="microsoft",
    label="Microsoft 365 / Outlook.com",
    kind="smtp",
    host="smtp.office365.com",
    port=587,
    security="starttls",
    imap_host="outlook.office365.com",
    imap_port=993,
    login_hint="Microsoft アカウントのパスワード",
    warning=(
        "Microsoft はパスワードでのメール接続（SMTP・IMAP）を止める方向で、"
        "このツールでは使えないことが多いです。別のメールサービスのアドレスを使ってください"
    ),
    supported=False,
)
CLOUDFLARE_ROUTING = Preset(
    provider="cloudflare_routing",
    label="Cloudflare のメール転送（Email Routing）",
    kind="smtp",
    host="",
    port=0,
    security="",
    imap_host="",
    imap_port=0,
    login_hint="",
    warning=(
        "このドメインは Cloudflare のメール転送だけを使っていて、"
        "送信や受信箱（SMTP・IMAP）がありません。"
        "転送先のアドレス（Gmail など）か、送受信できるメールサービスのアドレスを使ってください"
    ),
    supported=False,
)

#: フリーメールのドメイン → 設定
FREEMAIL: dict[str, Preset] = {
    "gmail.com": GMAIL,
    "googlemail.com": GMAIL,
    "yahoo.co.jp": YAHOO_JP,
    "ymail.ne.jp": YAHOO_JP,
    "icloud.com": ICLOUD,
    "me.com": ICLOUD,
    "mac.com": ICLOUD,
    "outlook.com": MICROSOFT,
    "outlook.jp": MICROSOFT,
    "hotmail.com": MICROSOFT,
    "hotmail.co.jp": MICROSOFT,
    "live.jp": MICROSOFT,
    "live.com": MICROSOFT,
    "msn.com": MICROSOFT,
}

#: MX のホスト名の末尾 → 設定（上から順に調べる）
MX_RULES: list[tuple[tuple[str, ...], Preset]] = [
    (("google.com", "googlemail.com"), GOOGLE_WORKSPACE),
    (("mail.protection.outlook.com", "outlook.com"), MICROSOFT),
    (("zoho.jp",), ZOHO_JP),
    (("zoho.com", "zohomail.com"), ZOHO),
    (("mail.icloud.com", "icloud.com"), ICLOUD),
    (("mx.cloudflare.net",), CLOUDFLARE_ROUTING),
]

MxLookup = Callable[[str], list[str]]


def lookup_mx(domain: str) -> list[str]:
    """MX のホスト名を優先度の高い順に返す。引けなければ空のリスト（例外は出さない）。"""
    import dns.exception
    import dns.resolver

    try:
        answer = dns.resolver.resolve(domain, "MX", lifetime=DNS_TIMEOUT)
    except (dns.exception.DNSException, OSError):
        return []
    records = sorted(
        ((int(r.preference), str(r.exchange).rstrip(".").lower()) for r in answer),
    )
    return [host for _, host in records if host]


def _domain(address: str) -> str:
    _, _, domain = address.strip().lower().rpartition("@")
    return domain.strip(".")


def detect(address: str, mx_lookup: MxLookup = lookup_mx) -> Preset | None:
    """メールアドレスから設定を判別する。判別できなければ None。"""
    domain = _domain(address)
    if not domain or "." not in domain or "@" not in address:
        return None
    if domain in FREEMAIL:
        return FREEMAIL[domain]
    mx = mx_lookup(domain)
    if not mx:
        return None
    for host in mx:
        for suffixes, preset in MX_RULES:
            if any(host == s or host.endswith("." + s) for s in suffixes):
                return preset
    # 知らないサービス: MX のホストで送受信できることが多い（レンタルサーバーなど）
    host = mx[0]
    return Preset(
        provider="other",
        label="契約しているメールサービス（推測）",
        kind="smtp",
        host=host,
        port=587,
        security="starttls",
        imap_host=host,
        imap_port=993,
        login_hint=(
            "そのメールアドレスのパスワード（メールサービスの管理画面で設定したもの）を入れてください"
        ),
        warning="受信サーバーの名前から推測した設定です。接続テストで失敗したら、"
        "契約しているサービスの「メールソフトの設定」の案内でホスト名とポートを確かめてください",
        guessed=True,
    )
