"""固定ルール（開発ドキュメント 3.7）。

送信の直前に毎回判定する。このモジュールは純粋な関数だけを持ち、DB・送信・画面に依存しない
（import-linter で強制）。ここにある上限値は「コード上の最大値」で、設定では下げられるが
上げられない（R-04）。AI と strategy/ からは変更できない（NFR-04）。

送信処理（mailer）は Clearance を引数に取る。Clearance は evaluate() だけが作れるので、
固定ルールを通らない送信経路は作れない。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

# ---- コード上の最大値・下限（9章の仮の値） -------------------------------------------

#: 1アドレスにつき1日の最大送信数
HARD_MAX_PER_ACCOUNT = 50
#: 新しいアドレスの慣らし（週ごとの段階）。段階0は1日10通から
WARMUP_CAPS: tuple[int, ...] = (10, 20, 35, 50)
#: 全体の1日の最大送信数の天井。実際の全体上限は「有効な送信アドレス数 × HARD_MAX_PER_ACCOUNT」で、
#: この値を超えない。月1万件（平日22日で1日約455通）に届くよう、10アドレス以上で約600通まで
HARD_MAX_TOTAL = 600
#: 送信間隔の下限（秒）。設定でこれより短くはできない
HARD_MIN_INTERVAL_SECONDS = 60
#: 問い合わせフォームからの送信の、1日の最大件数（9章の仮の値）
HARD_MAX_FORMS_PER_DAY = 20

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# ---- 入力 ------------------------------------------------------------------------------


@dataclass(frozen=True)
class SenderInfo:
    """固定フッターに載せる送信者情報（R-06）。"""

    name: str
    company: str
    address: str
    contact: str
    #: 署名の「その他」（営業時間など）。署名のいちばん下に入る。法定の表示は変えない
    signature: str = ""
    #: 部署・役職（名前の前に入る。例「営業部 部長」）
    title: str = ""
    #: ウェブサイト
    url: str = ""
    #: 署名を囲む線の形（LINE_STYLES のキー）と、「自分で入れる」ときの1行
    line: str = "thin"
    line_custom: str = ""

    def is_complete(self) -> bool:
        """特定電子メール法の表示に足りる中身があるか（空でないだけでなく、形も確かめる）。"""
        return not sender_problems(self)


#: 電話番号（例 03-1234-5678、0471234567、(03)1234-5678）
_PHONE_RE = re.compile(r"\d{2,4}[-‐ー−－()（）\s]{0,2}\d{2,4}[-‐ー−－()（）\s]{0,2}\d{3,4}")
_EMAIL_IN_TEXT_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_URL_RE = re.compile(r"https?://[^\s/]+\.[^\s]+")


def address_problem(address: str) -> str:
    """住所が表示に足りるか。足りなければ理由を返す（空なら問題なし）。"""
    address = address.strip()
    if not address:
        return "住所が空です"
    if len(address) < 6 or not re.search(r"\d", address):
        return "住所は番地まで書いてください（例: 東京都千代田区丸の内1-2-3）"
    return ""


def contact_problem(contact: str) -> str:
    """連絡先（苦情・お問い合わせの受付先）が表示に足りるか。"""
    contact = contact.strip()
    if not contact:
        return "連絡先が空です"
    if not (
        _PHONE_RE.search(contact) or _EMAIL_IN_TEXT_RE.search(contact) or _URL_RE.search(contact)
    ):
        return (
            "連絡先には、苦情・お問い合わせを受け付ける電話番号・メールアドレス・URL の"
            "どれかを書いてください"
        )
    return ""


def sender_problems(sender: SenderInfo) -> list[str]:
    """固定フッター（特定電子メール法の表示）に載せる送信者情報の不足を返す。

    法律が求めるのは「氏名または名称」・住所・連絡先。会社名（屋号）は任意（名前があればよい）。
    """
    problems = [
        p
        for p in (
            "" if sender.name.strip() else "送信者名が空です",
            address_problem(sender.address),
            contact_problem(sender.contact),
        )
        if p
    ]
    return problems


@dataclass(frozen=True)
class SendWindow:
    """送信時間帯（R-05）。days は 0=月曜 … 6=日曜。"""

    start: time
    end: time
    days: frozenset[int]
    tz: str = "Asia/Tokyo"

    def contains(self, now: datetime) -> bool:
        local = now.astimezone(ZoneInfo(self.tz))
        return local.weekday() in self.days and self.start <= local.time() < self.end


@dataclass(frozen=True)
class FormFacts:
    """フォーム送信（channel=form）の判定材料（R-09）。"""

    form_url: str | None
    #: AI が作り、検証済みの項目対応表があるか
    has_map: bool
    #: フォームに CAPTCHA があるか（調査時・対応表作成時に検出）
    captcha: bool
    #: 送る文面（固定の署名を含む）の文字数
    body_length: int
    #: フォームの文字数の上限（不明なら None）
    char_limit: int | None
    sent_today: int
    daily_cap: int


@dataclass(frozen=True)
class SendContext:
    """1件の下書きを、1つの送信アドレスで送ってよいかを判定するための材料。"""

    draft_id: int
    draft_status: str
    channel: str
    lead_eligibility: str
    lead_domain: str
    #: 事業内容が記録されているか（事業者であることの確認。空なら送らない）
    lead_has_business: bool
    recipient: str | None
    #: 宛先のメールアドレスが、本人のサイトや SNS に公表されていることを確認済みか
    recipient_published: bool
    suppressed_emails: frozenset[str]
    suppressed_domains: frozenset[str]
    #: すでに送信済み（または送信中）のドメイン。この下書き自身の分は含めない
    sent_domains: frozenset[str]
    account_id: int | None
    #: 送信元アドレス。固定フッターの「配信停止の受付先」に載せる
    account_address: str | None
    account_sent_today: int
    account_daily_cap: int
    account_warmup_stage: int
    total_sent_today: int
    total_daily_cap: int
    #: 有効な送信アドレスの数。全体の上限はこの数 × HARD_MAX_PER_ACCOUNT を超えない
    enabled_accounts: int
    now: datetime
    window: SendWindow
    last_sent_at: datetime | None
    min_interval_seconds: int
    sender: SenderInfo | None
    #: フォーム送信のときだけ渡す
    form: FormFacts | None = None


# ---- 出力 ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Reason:
    rule: str
    message: str


_TOKEN = object()


@dataclass(frozen=True)
class Clearance:
    """固定ルールを通ったことの証明。evaluate() と clear_self_test() だけが作る。"""

    draft_id: int
    #: メールの送信元アカウント。フォームでは None
    account_id: int | None
    #: メールなら宛先アドレス、フォームならフォームの URL
    recipient: str
    footer: str
    channel: str = "email"
    _token: object = field(repr=False, compare=False, default=None)

    def __post_init__(self) -> None:
        if self._token is not _TOKEN:
            raise PermissionError("Clearance は rules.evaluate() だけが作れます")


@dataclass(frozen=True)
class Decision:
    reasons: tuple[Reason, ...]
    clearance: Clearance | None

    @property
    def allowed(self) -> bool:
        return self.clearance is not None


# ---- 上限の計算 ------------------------------------------------------------------------


def effective_account_cap(configured: int, warmup_stage: int) -> int:
    """アドレス別の実効上限 = min(設定値, 慣らし段階の上限, コード上の最大値)。"""
    stage = min(max(warmup_stage, 0), len(WARMUP_CAPS) - 1)
    return max(0, min(configured, WARMUP_CAPS[stage], HARD_MAX_PER_ACCOUNT))


def effective_total_cap(configured: int, enabled_accounts: int) -> int:
    """全体の実効上限 = min(設定値, 有効なアドレス数 × 1アドレスの最大値, 天井)。"""
    linked = max(enabled_accounts, 0) * HARD_MAX_PER_ACCOUNT
    return max(0, min(configured, linked, HARD_MAX_TOTAL))


def effective_form_cap(configured: int) -> int:
    return max(0, min(configured, HARD_MAX_FORMS_PER_DAY))


def effective_min_interval(configured: int) -> int:
    return max(configured, HARD_MIN_INTERVAL_SECONDS)


def warmup_stage_for_age(age_days: int) -> int:
    """アドレスを登録してからの日数から慣らし段階を出す（1週ごとに1段階）。"""
    return min(max(age_days, 0) // 7, len(WARMUP_CAPS) - 1)


# ---- 固定フッター（R-06） ---------------------------------------------------------------

#: 送る根拠（公表されているアドレスへの送信。特定電子メール法 第3条第1項第4号）
BASIS_NOTE = "本メールは、貴社がウェブサイト等で公表されているメールアドレス宛にお送りしています。"
UNSUBSCRIBE_INSTRUCTION = (
    "今後このようなご連絡が不要な場合は、本メールに「配信停止」とご返信いただくか、"
    "下記の受付先までご連絡ください。以後、送信いたしません。"
)
#: 固定フッターで配信停止の受付先を示す行の見出し（返信の分類では、引用されたこの行を無視する）
OPTOUT_LABEL = "配信停止の受付先："


#: 署名の「その他」の上限
SIGNATURE_MAX_LINES = 5
SIGNATURE_MAX_CHARS = 200
#: 部署・役職と、自分で入れる線の上限（1行）
TITLE_MAX = 40
LINE_CUSTOM_MAX = 40
URL_MAX = 200

#: 署名を囲む線の形（キー: (画面の名前, 線)）。並びと法定の表示は変えられない。
#: 罫線の文字は、相手のメールソフトによって幅が少し違って見えることがある
LINE_STYLES: dict[str, tuple[str, str]] = {
    "thin": ("細い線", "─" * 24),
    "thick": ("太い線", "━" * 24),
    "double": ("二重線", "═" * 24),
    "hyphen": ("ハイフン", "-" * 40),
    "equal": ("イコール", "=" * 40),
    "stars": ("記号", " ".join(["＊"] * 12)),
    "none": ("線なし", ""),
    "custom": ("自分で入れる", ""),
}


def signature_problem(signature: str) -> str | None:
    """署名の「その他」の欄の問題を返す（なければ None）。"""
    lines = [ln for ln in signature.splitlines() if ln.strip()]
    if len(lines) > SIGNATURE_MAX_LINES:
        return f"署名のその他は {SIGNATURE_MAX_LINES} 行までにしてください"
    if len(signature) > SIGNATURE_MAX_CHARS:
        return f"署名のその他は {SIGNATURE_MAX_CHARS} 文字までにしてください"
    return None


def one_line_problem(value: str, label: str, limit: int) -> str | None:
    """1行で書く欄（部署・役職、自分で入れる線）の問題を返す。"""
    if "\n" in value or "\r" in value:
        return f"{label}は1行で書いてください"
    if len(value) > limit:
        return f"{label}は {limit} 文字までにしてください"
    return None


def url_problem(value: str) -> str | None:
    """ウェブサイトの欄の問題を返す（空なら問題なし）。"""
    v = value.strip()
    if not v:
        return None
    if not v.startswith(("https://", "http://")) or any(c.isspace() for c in v):
        return "ウェブサイトは https:// から始まるアドレスを1つ書いてください"
    if len(v) > URL_MAX:
        return f"ウェブサイトは {URL_MAX} 文字までにしてください"
    return None


def line_custom_problem(value: str) -> str | None:
    """自分で入れる線の問題を返す（アドレスは入れられない）。"""
    if problem := one_line_problem(value, "自分で入れる線", LINE_CUSTOM_MAX):
        return problem
    if "://" in value or "@" in value:
        return "自分で入れる線には、アドレスを入れられません"
    return None


def signature_line(sender: SenderInfo) -> str:
    """署名を囲む線。知らない形や、空の「自分で入れる」は細い線にする。"""
    if sender.line == "custom":
        return sender.line_custom.strip() or LINE_STYLES["thin"][1]
    return LINE_STYLES.get(sender.line, LINE_STYLES["thin"])[1]


def _extra_lines(sender: SenderInfo) -> list[str]:
    return [ln.strip() for ln in sender.signature.splitlines() if ln.strip()]


def _name_line(sender: SenderInfo, sep: str = "\u3000") -> str:
    title = sender.title.strip()
    return f"{title}{sep}{sender.name}" if title else sender.name


_CONTACT_SPLIT = re.compile(r"\s+[/|]\s+|[／｜\n]+")
_CONTACT_MAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_CONTACT_PHONE = re.compile(r"[+＋]?[0-9０-９][0-9０-９\-‐－ー()（） ]{7,}[0-9０-９]")
_MAIL_LABEL = re.compile(r"(?:e-?mail|mail|メールアドレス|メール)\s*[:：]?\s*", re.IGNORECASE)
_TEL_LABEL = re.compile(r"(?:tel|電話番号|電話)\s*[.:：]?\s*", re.IGNORECASE)


def _contact_part(part: str) -> list[str]:
    mail = _CONTACT_MAIL.search(part)
    rest = part
    if mail:
        rest = _MAIL_LABEL.sub("", part[: mail.start()] + " " + part[mail.end() :]).strip()
    phone = _TEL_LABEL.sub("", rest, count=1).strip()
    if rest and not _CONTACT_PHONE.fullmatch(phone):
        return [part]  # 見分けられない書き方（FAX・携帯・受付時間など）は、書いたまま載せる
    out = [f"TEL: {phone}"] if rest else []
    return [*out, f"Mail: {mail.group(0)}"] if mail else out


def contact_lines(contact: str) -> list[str]:
    """連絡先を1行ずつに分け、電話に TEL:、メールに Mail: を付ける（付いていれば形をそろえる）。"""
    parts = [p.strip() for p in _CONTACT_SPLIT.split(contact) if p.strip()]
    return [line for p in parts for line in _contact_part(p)]


def _web_lines(sender: SenderInfo) -> list[str]:
    url = sender.url.strip()
    return [f"HP: {url}"] if url else []


def signature_lines(sender: SenderInfo) -> list[str]:
    """署名の中身。日本のビジネスメールの順に並べる。

    会社名 → 部署・役職と名前 → 住所 → 連絡先 → サイト → その他。
    """
    lines = [sender.company, _name_line(sender), sender.address]
    out = [*lines, *contact_lines(sender.contact), *_web_lines(sender), *_extra_lines(sender)]
    return [line for line in out if line.strip()]  # 会社名などの任意の欄が空なら、行ごと出さない


def build_footer(sender: SenderInfo, optout_address: str) -> str:
    """固定フッター（R-06）。署名（送信者名・住所・連絡先）と、配信停止の方法と受付先を必ず載せる。

    署名は選んだ線で囲む。法定の案内は、署名の下に分けて置く（線の形では変わらない）。
    """
    body = "\n".join(signature_lines(sender))
    line = signature_line(sender) if sender.line != "none" else ""
    signature = f"{line}\n{body}\n{line}\n" if line else f"{body}\n\n"
    return (
        f"\n\n{signature}{BASIS_NOTE}\n{UNSUBSCRIBE_INSTRUCTION}\n{OPTOUT_LABEL}{optout_address}\n"
    )


FORM_OPTOUT = "今後このようなご連絡が不要な場合は、お手数ですが下記までお知らせください。"


def build_form_footer(sender: SenderInfo) -> str:
    """フォームに書く文面の末尾に付ける署名（送信者情報と停止の方法）。

    フォームは文字数に上限があるので、線は付けず、会社名と部署・役職と名前を1行にする。
    """
    lines = [f"{sender.company} {_name_line(sender, ' ')}".strip(), sender.address]
    lines += [*contact_lines(sender.contact), *_web_lines(sender), *_extra_lines(sender)]
    body = "\n".join(line for line in lines if line.strip())
    return f"\n\n{body}\n{FORM_OPTOUT}\n"


# ---- 判定 ------------------------------------------------------------------------------


def email_domain(address: str) -> str:
    return address.rsplit("@", 1)[-1].strip().lower()


#: 多くの人が共有するメールのドメイン（フリーメール・携帯会社・プロバイダー）。
#: R-07（同じ相手に2通目を送らない）は、これらのドメインではドメインではなくアドレスで判定する。
#: ドメインで判定すると、Gmail の事業者に1通送っただけで、
#: Gmail を使う他の事業者すべてに送れなくなるため。
SHARED_MAIL_DOMAINS: frozenset[str] = frozenset(
    {
        # フリーメール
        "gmail.com",
        "googlemail.com",
        "yahoo.co.jp",
        "ymail.ne.jp",
        "yahoo.com",
        "icloud.com",
        "me.com",
        "mac.com",
        "outlook.com",
        "outlook.jp",
        "hotmail.com",
        "hotmail.co.jp",
        "live.com",
        "live.jp",
        "msn.com",
        "aol.com",
        "zohomail.com",
        "proton.me",
        "protonmail.com",
        "gmx.com",
        # 携帯会社
        "docomo.ne.jp",
        "ezweb.ne.jp",
        "au.com",
        "softbank.ne.jp",
        "i.softbank.jp",
        "ymobile.ne.jp",
        "rakumail.jp",
        # プロバイダー（サブドメインを含む）
        "nifty.com",
        "biglobe.ne.jp",
        "so-net.ne.jp",
        "ocn.ne.jp",
        "plala.or.jp",
        "odn.ne.jp",
        "dion.ne.jp",
        "excite.co.jp",
    }
)


def is_shared_mail_domain(domain: str) -> bool:
    domain = domain.strip().lower()
    return any(domain == d or domain.endswith("." + d) for d in SHARED_MAIL_DOMAINS)


def recipient_key(address: str) -> str:
    """R-07 で「同じ相手」とみなすための鍵。

    会社のドメインならドメイン（同じ会社の別のアドレスにも2通目を送らない）。
    フリーメールなど多くの人が共有するドメインなら、アドレスそのもの。
    """
    address = address.strip().lower()
    domain = email_domain(address)
    return address if is_shared_mail_domain(domain) else domain


def is_valid_email(address: str) -> bool:
    return bool(_EMAIL_RE.match(address))


#: 自分宛てのテスト送信は、1アドレス1日この通数まで
SELF_TEST_MAX_PER_DAY = 3


def clear_self_test(account_id: int, address: str, sender: SenderInfo, sent_today: int) -> Decision:
    """送信アドレス自身に1通だけ送るテスト（見た目と届き方の確認）を判定する。

    宛先は送信アドレス自身に固定する（営業先には送れない）。固定フッターは営業のメールと同じものを付ける。
    自分宛てのテストなので、送信者情報（基本情報）が空でも送れる（入っている分だけフッターに載る）。
    """
    reasons: list[Reason] = []
    if sent_today >= SELF_TEST_MAX_PER_DAY:
        reasons.append(
            Reason("R-04", f"自分宛てのテスト送信は、1日 {SELF_TEST_MAX_PER_DAY} 通までです")
        )
    if reasons:
        return Decision(tuple(reasons), None)
    clearance = Clearance(
        draft_id=0,
        account_id=account_id,
        recipient=address,
        footer=build_footer(sender, address),
        _token=_TOKEN,
    )
    return Decision((), clearance)


def evaluate(ctx: SendContext) -> Decision:
    """R-01〜R-09 を判定し、送れない理由をすべて返す。送れる場合は Clearance を付ける。"""
    reasons: list[Reason] = []

    # R-01 承認済みだけ
    if ctx.draft_status != "approved":
        reasons.append(Reason("R-01", f"承認されていません（状態: {ctx.draft_status}）"))

    recipient = (ctx.recipient or "").strip().lower()
    recipient_domain = email_domain(recipient) if recipient else ""
    lead_domain = ctx.lead_domain.lower()

    # R-02 停止リスト
    if recipient and recipient in ctx.suppressed_emails:
        reasons.append(Reason("R-02", "停止リストに登録されたアドレスです"))
    domains = {d for d in (recipient_domain, lead_domain) if d}
    if domains & ctx.suppressed_domains:
        reasons.append(Reason("R-02", "停止リストに登録されたドメインです"))

    # R-03 適格判定 ok だけ。事業者であること。メールは本人が公表した宛先だけ
    if not ctx.lead_has_business:
        reasons.append(
            Reason("R-03", "事業内容が確認できていません（事業者であることを確認してから送ります）")
        )
    if ctx.lead_eligibility != "ok":
        reasons.append(Reason("R-03", f"適格判定が ok ではありません（{ctx.lead_eligibility}）"))
    form = ctx.form
    if ctx.channel == "form":
        if form is None or not form.form_url:
            reasons.append(Reason("R-03", "問い合わせフォームの URL がありません"))
    elif not (recipient and is_valid_email(recipient)):
        reasons.append(Reason("R-03", "送信先のメールアドレスがないか、形式が不正です"))
    elif not ctx.recipient_published:
        reasons.append(
            Reason("R-03", "本人が公表している事業用アドレスであることを確認できていません")
        )

    # R-04 1日上限（メールはアドレス別・全体、フォームはフォームの上限）
    if ctx.channel == "form":
        cap = effective_form_cap(form.daily_cap if form else 0)
        if form is None or form.sent_today >= cap:
            reasons.append(Reason("R-04", f"フォーム送信の1日上限（{cap}件）に達しています"))
    else:
        if ctx.account_id is None:
            reasons.append(Reason("R-04", "上限に空きのある送信アドレスがありません"))
        else:
            cap = effective_account_cap(ctx.account_daily_cap, ctx.account_warmup_stage)
            if ctx.account_sent_today >= cap:
                reasons.append(Reason("R-04", f"このアドレスの1日上限（{cap}通）に達しています"))
        total_cap = effective_total_cap(ctx.total_daily_cap, ctx.enabled_accounts)
        if ctx.total_sent_today >= total_cap:
            reasons.append(Reason("R-04", f"全体の1日上限（{total_cap}通）に達しています"))

    # R-09 フォーム：対応表がない・CAPTCHA・文字数超過なら送らない
    if ctx.channel == "form" and form is not None:
        if not form.has_map:
            reasons.append(Reason("R-09", "フォームの項目対応表がありません"))
        if form.captcha:
            reasons.append(Reason("R-09", "フォームに CAPTCHA があります"))
        if form.char_limit is not None and form.body_length > form.char_limit:
            reasons.append(
                Reason(
                    "R-09",
                    f"文面が {form.body_length} 文字で、"
                    f"フォームの上限 {form.char_limit} 文字を超えています",
                )
            )

    # R-05 送信時間帯
    if not ctx.window.contains(ctx.now):
        reasons.append(Reason("R-05", "送信時間帯の外です"))

    # R-06 送信者情報（固定フッター）
    if ctx.sender is None:
        reasons.append(Reason("R-06", "送信者情報（名前・会社・住所・連絡先）が未設定です"))
    elif problems := sender_problems(ctx.sender):
        reasons.append(Reason("R-06", "送信者情報が足りません: " + " / ".join(problems)))

    # R-07 同じ相手に2通目を送らない。相手は会社のドメインで判定する
    # （フリーメールなど共有のドメインは、ドメインではなくアドレスで判定する）
    keys = {k for k in (recipient_key(recipient) if recipient else "", lead_domain) if k}
    if keys & ctx.sent_domains:
        reasons.append(Reason("R-07", "この相手（同じドメインかアドレス）にはすでに送信しています"))

    # R-08 送信間隔
    interval = effective_min_interval(ctx.min_interval_seconds)
    if ctx.last_sent_at is not None and ctx.now - ctx.last_sent_at < timedelta(seconds=interval):
        reasons.append(Reason("R-08", f"前回の送信から {interval} 秒たっていません"))

    if reasons or ctx.sender is None:
        return Decision(tuple(reasons), None)
    if ctx.channel == "form" and form is not None and form.form_url:
        return Decision(
            (),
            Clearance(
                draft_id=ctx.draft_id,
                account_id=None,
                recipient=form.form_url,
                footer=build_form_footer(ctx.sender),
                channel="form",
                _token=_TOKEN,
            ),
        )
    if ctx.account_id is None or not ctx.account_address:
        return Decision((Reason("R-04", "送信元アドレスがありません"),), None)
    clearance = Clearance(
        draft_id=ctx.draft_id,
        account_id=ctx.account_id,
        recipient=recipient,
        footer=build_footer(ctx.sender, ctx.account_address),
        _token=_TOKEN,
    )
    return Decision((), clearance)


# ---- 届き方の見張り（#6） ---------------------------------------------------------------
# 届かなかった割合が高いアドレスから送り続けると、送信アカウントが止められる。
# 直近 BOUNCE_WINDOW 通のうち、届かなかった割合と数の両方で決める
# （送った数が少ないうちに、1通で止まらないように）。

BOUNCE_WINDOW = 100
BOUNCE_WARN_RATE = 0.03
BOUNCE_WARN_MIN = 2
BOUNCE_STOP_RATE = 0.05
BOUNCE_STOP_MIN = 3


def bounce_verdict(sent: int, bounced: int) -> str:
    """直近の送信数と、そのうち届かなかった数から、ok / warn（注意）/ stop（止める）を返す。"""
    if sent <= 0:
        return "ok"
    rate = bounced / sent
    if bounced >= BOUNCE_STOP_MIN and rate >= BOUNCE_STOP_RATE:
        return "stop"
    if bounced >= BOUNCE_WARN_MIN and rate >= BOUNCE_WARN_RATE:
        return "warn"
    return "ok"
