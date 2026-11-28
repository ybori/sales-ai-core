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
class Step:
    """登録の前にすること（画面に番号付きで出す）。url があればそのページを開くボタンを付ける。"""

    text: str
    url: str = ""
    link_label: str = ""


#: Trouble.when の値。接続テストの失敗の種類と合わせる
AUTH = "auth"  # ログインを断られた
IMAP = "imap"  # 送信はできたが、受信（IMAP）だけ失敗した
SETUP = "setup"  # 作成ページなどで止まった（接続テストの前）


@dataclass(frozen=True)
class Trouble:
    """うまくいかないときの対処。"""

    when: str
    #: どうなったら（画面に出る文言など）
    symptom: str
    #: 何をすればよいか
    fix: str
    url: str = ""
    link_label: str = ""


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
    #: 登録の前にすること（順番どおり）
    steps: tuple[Step, ...] = ()
    #: うまくいかないとき
    troubles: tuple[Trouble, ...] = ()
    #: 個人向けのフリーメールか（営業の送信元にはすすめない）
    personal: bool = False

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        if self.personal:
            d["personal_note"] = PERSONAL_NOTE
        return d

    def troubles_for(self, when: str) -> list[Trouble]:
        return [t for t in self.troubles if t.when == when]


#: 個人向けのフリーメールを登録するときの注意
PERSONAL_NOTE = (
    "個人向けのメールアドレスです。試すことはできますが、営業の送信元には、"
    "会社の独自ドメインのアドレス（例 sales@会社のドメイン）をすすめます。"
    "個人のアドレスからの営業メールは信用されにくく迷惑メールにも入りやすいうえ、"
    "苦情が続くとふだん使っているアカウントごと止められることがあります"
)
#: どのサービスでも最後にすること
_FINISH = Step(
    "「パスワード」欄に貼り付けて「接続テスト」を押し、送信と受信が両方「成功」になったら「登録する」を押します"
)


_GOOGLE_HINT = (
    "Google アカウントのパスワードではなく「アプリパスワード」（16文字）を入れてください。"
    "2段階認証をオンにすると作れます"
)
_GOOGLE_URL = "https://myaccount.google.com/apppasswords"

_GOOGLE_STEPS = (
    Step(
        "このメールアドレスの Google アカウントにログインした状態で、2段階認証をオンにします"
        "（すでにオンなら次へ）",
        "https://myaccount.google.com/signinoptions/twosv",
        "2段階認証の設定を開く",
    ),
    Step(
        "アプリパスワードのページで、アプリ名に「営業AI」と入れて「作成」を押します",
        _GOOGLE_URL,
        "アプリパスワードのページを開く",
    ),
    Step(
        "黄色い枠に出た16文字をコピーします（間の空白は入ったままでかまいません）。"
        "閉じると二度と表示されないので、閉じてしまったら作り直します"
    ),
    _FINISH,
)
_GOOGLE_TROUBLES = (
    Trouble(
        SETUP,
        "アプリパスワードのページで「お探しの設定は、お使いのアカウントでは利用できません」と出る",
        "2段階認証がオフです。1. の2段階認証をオンにしてから、もう一度開いてください",
        "https://myaccount.google.com/signinoptions/twosv",
        "2段階認証の設定を開く",
    ),
    Trouble(
        AUTH,
        "接続テストで「ログインを断られました」と出る",
        "Google アカウントのふだんのパスワードでは接続できません。"
        "アプリパスワード（16文字）を作って入れてください。作り直した場合は、新しいものを入れます",
        _GOOGLE_URL,
        "アプリパスワードのページを開く",
    ),
)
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
    steps=_GOOGLE_STEPS,
    troubles=(
        *_GOOGLE_TROUBLES,
        Trouble(
            SETUP,
            "「高度な保護機能プログラム」に登録していて、アプリパスワードを作れない",
            "そのアカウントでは使えません。別のメールアドレスを使ってください",
        ),
    ),
    personal=True,
)
_ADMIN = "https://admin.google.com/"
GOOGLE_WORKSPACE = replace(
    GMAIL,
    provider="google_workspace",
    label="Google Workspace（独自ドメインの Gmail）",
    warning="会社の管理者が、アプリパスワードや IMAP を禁止していると接続できません",
    troubles=(
        *_GOOGLE_TROUBLES,
        Trouble(
            SETUP,
            "2段階認証をオンにできない、またはアプリパスワードのページが使えない",
            "会社の Google Workspace の管理者に頼んでください。"
            "管理コンソールの「セキュリティ」→「認証」→"
            "「2段階認証プロセス」で「ユーザーが2段階認証プロセスを有効にできるようにする」をオンにします",
            _ADMIN,
            "管理コンソールを開く（管理者）",
        ),
        Trouble(
            IMAP,
            "接続テストで、送信は成功し、受信（IMAP）だけ失敗する",
            "会社の Google Workspace の管理者に頼んでください。"
            "管理コンソールの「アプリ」→「Google Workspace」→"
            "「Gmail」→「エンドユーザーのアクセス」→「POP と IMAP アクセス」で、IMAP を許可します",
            _ADMIN,
            "管理コンソールを開く（管理者）",
        ),
    ),
    personal=False,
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
    steps=(
        Step(
            "Yahoo!メールを開き、右上の「設定・利用規約」→「メールの設定」→"
            "「IMAP/POP/SMTPアクセスとメール転送」で、"
            "「Yahoo! JAPAN公式サービス以外からのアクセスも有効にする」"
            "を選んで保存します",
            "https://mail.yahoo.co.jp/",
            "Yahoo!メールを開く",
        ),
        Step("パスワードは、Yahoo! JAPAN ID のログインパスワードです"),
        _FINISH,
    ),
    troubles=(
        Trouble(
            AUTH,
            "接続テストで「ログインを断られました」と出る",
            "1. の「公式サービス以外からのアクセス」が有効か確かめてください。"
            "ID にパスワードを設定していない（SMS や顔認証だけでログインしている）場合は、"
            "先に Yahoo! JAPAN ID のパスワードを設定します",
            "https://mail.yahoo.co.jp/",
            "Yahoo!メールを開く",
        ),
    ),
    personal=True,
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
    steps=(
        Step(
            "Apple アカウントのページにサインインし、"
            "「サインインとセキュリティ」→「App 用パスワード」で、"
            "名前に「営業AI」と入れて作成します（2ファクタ認証がオンのときだけ作れます）",
            "https://account.apple.com/account/manage",
            "Apple アカウントのページを開く",
        ),
        Step("表示された App 用パスワードをコピーします"),
        _FINISH,
    ),
    troubles=(
        Trouble(
            AUTH,
            "接続テストで「ログインを断られました」と出る",
            "Apple アカウントのふだんのパスワードでは接続できません。"
            "App 用パスワードを作って入れてください",
            "https://account.apple.com/account/manage",
            "Apple アカウントのページを開く",
        ),
    ),
    personal=True,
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
    steps=(
        Step(
            "Zoho Mail の「設定」→「メールアカウント」→「IMAP」で、IMAP アクセスをオンにします",
            "https://mail.zoho.jp/",
            "Zoho Mail を開く",
        ),
        Step(
            "2段階認証を使っていれば、Zoho アカウントの「セキュリティ」→"
            "「アプリケーション固有のパスワード」で、"
            "名前に「営業AI」と入れて作成します。使っていなければ、ふだんのパスワードでかまいません",
            "https://accounts.zoho.jp/home#security/app_password",
            "Zoho アカウントを開く",
        ),
        _FINISH,
    ),
    troubles=(
        Trouble(
            AUTH,
            "接続テストで「ログインを断られました」と出る",
            "2段階認証を使っている場合は、アプリケーション固有のパスワードを入れてください",
            "https://accounts.zoho.jp/home#security/app_password",
            "Zoho アカウントを開く",
        ),
        Trouble(
            IMAP,
            "接続テストで、送信は成功し、受信（IMAP）だけ失敗する",
            "Zoho Mail の設定で、IMAP アクセスをオンにしてください",
            "https://mail.zoho.jp/",
            "Zoho Mail を開く",
        ),
    ),
)
ZOHO = replace(
    ZOHO_JP,
    provider="zoho",
    label="Zoho Mail",
    host="smtp.zoho.com",
    imap_host="imap.zoho.com",
    steps=tuple(replace(st, url=st.url.replace("zoho.jp", "zoho.com")) for st in ZOHO_JP.steps),
    troubles=tuple(replace(t, url=t.url.replace("zoho.jp", "zoho.com")) for t in ZOHO_JP.troubles),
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
    steps=(
        Step(
            "このアドレスは使えないので、別のメールサービスのアドレス"
            "（Google Workspace・Zoho Mail・レンタルサーバーのメールなど）を入れてください"
        ),
    ),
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
    steps=(
        Step(
            "送受信できるメールボックスを用意し"
            "（Google Workspace・Zoho Mail・レンタルサーバーのメールなど）、"
            "そのアドレスを入れてください"
        ),
    ),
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
        steps=OTHER_STEPS,
        troubles=OTHER_TROUBLES,
    )


#: 判別できなかった・レンタルサーバーなどのときの手順
OTHER_STEPS = (
    Step(
        "契約しているメールサービス（レンタルサーバーなど）の管理画面かサポートページで、"
        "「メールソフトの設定」の案内を開きます（例「Xserver メールソフト 設定」で検索）"
    ),
    Step(
        "そこに書かれた送信（SMTP）と受信（IMAP）のサーバー名・ポートを、"
        "下の「送信・受信の設定」と見比べ、違っていれば直します"
    ),
    Step(
        "パスワードは、そのメールアドレスを作ったときに管理画面で決めたものです。"
        "分からなければ、管理画面でパスワードを変更して、新しいものを使います"
    ),
    _FINISH,
)
OTHER_TROUBLES = (
    Trouble(
        AUTH,
        "接続テストで「ログインを断られました」と出る",
        "メールサービスの管理画面で、そのアドレスのパスワードを変更し、新しいパスワードを入れてください。"
        "ユーザー名がメールアドレスと違うサービスもあるので、「メールソフトの設定」の案内も確かめます",
    ),
    Trouble(
        IMAP,
        "接続テストで、送信は成功し、受信（IMAP）だけ失敗する",
        "「メールソフトの設定」の案内で、IMAP のサーバー名とポート（ふつうは 993）を確かめて、"
        "「送信・受信の設定」を直してください",
    ),
)


def unknown_guide() -> dict[str, Any]:
    """判別できなかったときに画面と AI に返す案内。"""
    return {
        "found": False,
        "steps": [asdict(st) for st in OTHER_STEPS],
        "troubles": [asdict(t) for t in OTHER_TROUBLES],
    }


def troubles_after_test(
    preset: Preset | None, smtp_ok: bool, smtp_detail: str, imap_ok: bool | None
) -> list[Trouble]:
    """接続テストの結果に合う「次に試すこと」を返す。

    ログインを断られたら AUTH、送信はできて受信だけ失敗したら IMAP の対処。
    """
    from salesai.connectivity import AUTH_FAILED

    if not smtp_ok and smtp_detail.startswith(AUTH_FAILED):
        when = AUTH
    elif smtp_ok and imap_ok is False:
        when = IMAP
    else:
        return []
    troubles = preset.troubles if preset is not None else OTHER_TROUBLES
    return [t for t in troubles if t.when == when]
