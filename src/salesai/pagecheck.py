"""メールアドレスの掲載ページの確認（登録時だけ行う。2026-11-27 決定）。

リードにメールアドレスを登録するとき、スクリプト自身が掲載ページ（email_source_url）を読み込み、
  1. そのアドレスがページに載っていること
  2. ページに、広告・宣伝・営業のメールを断る表示がないこと
を確かめる。確かめられなければ、メールアドレスは登録しない。

通信先は営業先のサイトだけ（NFR-02 の範囲）。urllib.request を読み込めるのはこのモジュールだけ
（scripts/check_policy.py）。
"""

from __future__ import annotations

import html
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

TIMEOUT_SECONDS = 15
MAX_BYTES = 3_000_000
USER_AGENT = "Mozilla/5.0 (compatible; salesai-pagecheck/0.1)"

Fetcher = Callable[[str], str]

_SCRIPT_RE = re.compile(r"<(script|style|noscript)\b.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_MAILTO_RE = re.compile(r"mailto:([^\"'?>\s]+)", re.IGNORECASE)
_CHARSET_RE = re.compile(rb"<meta[^>]+charset=[\"']?([A-Za-z0-9_\-]+)", re.IGNORECASE)
#: よくある「@ を隠す」書き方。画像のアドレスは読めない
_OBFUSCATIONS = (
    (re.compile(r"\s*[\[\(（【［]\s*(at|アット)\s*[\]\)）】］]\s*", re.IGNORECASE), "@"),
    (re.compile(r"\s*[\[\(（【［]\s*(dot|ドット)\s*[\]\)）】］]\s*", re.IGNORECASE), "."),
    (re.compile(r"＠"), "@"),
    (re.compile(r"．"), "."),
)


@dataclass(frozen=True)
class PageCheck:
    ok: bool
    reason: str = ""
    #: 拒否の表示が見つかったときの文言
    refusal: str = ""


def fetch(url: str) -> str:
    """ページを読み込んで文字列で返す。失敗したら OSError（urllib.error.URLError を含む）。"""
    if not url.lower().startswith(("http://", "https://")):
        raise OSError("http(s) の URL ではありません")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310
    with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as res:  # noqa: S310
        raw: bytes = res.read(MAX_BYTES)
        charset: str | None = res.headers.get_content_charset()
    if not charset:
        m = _CHARSET_RE.search(raw[:4096])
        charset = m.group(1).decode("ascii") if m else "utf-8"
    try:
        return raw.decode(charset, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def page_text(source: str) -> tuple[str, set[str]]:
    """HTML から、読める文字と mailto のアドレスを取り出す。"""
    mailtos = {html.unescape(m).strip().lower() for m in _MAILTO_RE.findall(source)}
    text = _TAG_RE.sub(" ", _SCRIPT_RE.sub(" ", source))
    text = html.unescape(text)
    for pattern, repl in _OBFUSCATIONS:
        text = pattern.sub(repl, text)
    return re.sub(r"[ \t\r\f\v]+", " ", text), mailtos


def check(url: str, email: str, fetcher: Fetcher | None = None) -> PageCheck:
    """掲載ページにアドレスが載っていて、拒否の表示がないかを確かめる。"""
    from salesai.textcheck import detect_no_solicit

    try:
        source = (fetcher or fetch)(url)
    except (OSError, urllib.error.URLError, ValueError) as e:
        return PageCheck(
            False,
            f"掲載ページを読み込めませんでした（{type(e).__name__}）。"
            "ページが公開されているか、URL が正しいかを確かめてください。"
            "ログインが必要なページ（Instagram など）では確認できないため、"
            "本人の公式サイトに載っているアドレスを使ってください",
        )
    text, mailtos = page_text(source)
    target = email.strip().lower()
    if target not in mailtos and target not in text.lower():
        return PageCheck(
            False,
            f"掲載ページ（{url}）に {email} が見つかりません。"
            "アドレスが文字で載っているページを指定してください（画像のアドレスは確認できません）",
        )
    refusal = detect_no_solicit(text)
    if refusal:
        return PageCheck(False, f"掲載ページに送信を断る表示があります:「{refusal}」", refusal)
    return PageCheck(True)


# ---- 定型ページの事前確認（lead precheck） ------------------------------------------------
#
# 営業先のサイトのトップと、お問い合わせ・プライバシーポリシー・特定商取引法の表記・会社概要の
# ページを、最大 PRECHECK_MAX_PAGES ページだけ読み、AI が読む前に機械で分かることを返す。
# robots.txt を守り、ページの間は PRECHECK_INTERVAL 秒あける。Instagram などの SNS は読まず、
# サイトからリンクされている URL を拾うだけ（ログインしない・自動で読み込まない）。

PRECHECK_MAX_PAGES = 5
PRECHECK_INTERVAL = 1.0
_HREF_RE = re.compile(
    r"<a\b[^>]*href=[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>", re.IGNORECASE | re.DOTALL
)
_EMAIL_TEXT_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PREF_RE = re.compile(
    r"(北海道|青森県|岩手県|宮城県|秋田県|山形県|福島県|茨城県|栃木県|群馬県|埼玉県|千葉県|東京都|"
    r"神奈川県|新潟県|富山県|石川県|福井県|山梨県|長野県|岐阜県|静岡県|愛知県|三重県|滋賀県|京都府|"
    r"大阪府|兵庫県|奈良県|和歌山県|鳥取県|島根県|岡山県|広島県|山口県|徳島県|香川県|愛媛県|高知県|"
    r"福岡県|佐賀県|長崎県|熊本県|大分県|宮崎県|鹿児島県|沖縄県)"
    r"[^\s、。,]{1,8}?[市区町村郡]"
)
_CAPTCHA_RE = re.compile(r"g-recaptcha|h-captcha|cf-turnstile|recaptcha/api|hcaptcha\.com", re.I)
_FORM_RE = re.compile(r"<form\b.*?</form>", re.IGNORECASE | re.DOTALL)
#: 読みに行くページ（リンクの文字か URL に含まれる言葉）
_PAGE_KINDS = (
    ("contact", ("お問い合わせ", "お問合せ", "問い合わせ", "contact", "inquiry")),
    ("tokushoho", ("特定商取引", "特商法", "tokushoho", "commercial", "law")),
    ("company", ("会社概要", "会社案内", "企業情報", "運営会社", "about", "company", "profile")),
    ("privacy", ("プライバシー", "個人情報", "privacy")),
)
_SNS_HOSTS = {
    "instagram": "instagram.com/",
    "x": ("twitter.com/", "x.com/"),
    "facebook": "facebook.com/",
    "youtube": "youtube.com/",
    "tiktok": "tiktok.com/",
    "line": "lin.ee/",
}


def _same_site(base: str, href: str) -> str | None:
    from urllib.parse import urljoin, urlparse

    url = urljoin(base, href.strip())
    a, b = urlparse(base), urlparse(url)
    if b.scheme not in ("http", "https"):
        return None
    host_a = (a.hostname or "").removeprefix("www.")
    host_b = (b.hostname or "").removeprefix("www.")
    return url.split("#", 1)[0] if host_a and host_a == host_b else None


def _robots_allows(url: str, fetcher: Fetcher) -> bool:
    import urllib.robotparser
    from urllib.parse import urlparse

    p = urlparse(url)
    robots = f"{p.scheme}://{p.netloc}/robots.txt"
    try:
        text = fetcher(robots)
    except (OSError, urllib.error.URLError, ValueError):
        return True  # robots.txt がなければ、読んでよい
    rp = urllib.robotparser.RobotFileParser()
    rp.parse(text.splitlines())
    return rp.can_fetch(USER_AGENT, url)


def precheck(
    url: str,
    fetcher: Fetcher | None = None,
    sleep: Callable[[float], None] | None = None,
) -> dict[str, object]:
    """サイトの定型ページを読み、機械で分かることを返す（AI が読む前の下調べ）。"""
    import time

    from salesai.textcheck import detect_no_solicit

    get = fetcher or fetch
    wait = sleep or time.sleep
    out: dict[str, object] = {
        "url": url,
        "pages": [],
        "emails": [],
        "refusals": [],
        "prefectures": [],
        "forms": [],
        "sns": {},
        "kinds_found": [],
        "errors": [],
    }
    if not _robots_allows(url, get):
        out["errors"] = ["robots.txt で読まないよう求められているため、読みませんでした"]
        return out
    queue: list[tuple[str, str]] = [("top", url)]
    seen: set[str] = set()
    emails: dict[str, str] = {}
    refusals: list[dict[str, str]] = []
    prefs: list[str] = []
    forms: list[dict[str, object]] = []
    sns: dict[str, list[str]] = {}
    pages: list[dict[str, str]] = []
    errors: list[str] = []
    while queue and len(pages) < PRECHECK_MAX_PAGES:
        kind, page = queue.pop(0)
        if page in seen:
            continue
        seen.add(page)
        if pages:
            wait(PRECHECK_INTERVAL)
        try:
            source = get(page)
        except (OSError, urllib.error.URLError, ValueError) as err:
            errors.append(f"{page}: 読み込めませんでした（{type(err).__name__}）")
            continue
        pages.append({"kind": kind, "url": page})
        text, mailtos = page_text(source)
        for found in sorted(mailtos | {m.lower() for m in _EMAIL_TEXT_RE.findall(text)}):
            if rules_email_ok(found):
                emails.setdefault(found, page)
        refusal = detect_no_solicit(text)
        if refusal:
            refusals.append({"text": refusal, "url": page})
        for m in _PREF_RE.finditer(text):
            name = m.group(1)
            if name not in prefs:
                prefs.append(name)
        for form in _FORM_RE.findall(source):
            if re.search(r"<textarea\b", form, re.I):
                forms.append({"url": page, "captcha": bool(_CAPTCHA_RE.search(source))})
        for href, label in _HREF_RE.findall(source):
            low = href.lower()
            for name, hosts in _SNS_HOSTS.items():
                hs = (hosts,) if isinstance(hosts, str) else hosts
                if any(h in low for h in hs) and href not in sns.get(name, []):
                    sns.setdefault(name, []).append(href.split("?", 1)[0])
            if kind != "top":
                continue
            link_text = _TAG_RE.sub("", label)
            for page_kind, words in _PAGE_KINDS:
                if any(w.lower() in (link_text + " " + low).lower() for w in words):
                    target = _same_site(url, href)
                    if target and target not in seen and all(t != target for _, t in queue):
                        queue.append((page_kind, target))
                    break
    out.update(
        pages=pages,
        emails=[{"email": e, "url": u} for e, u in emails.items()],
        refusals=refusals,
        prefectures=prefs,
        forms=forms,
        sns={k: v[:3] for k, v in sns.items()},
        kinds_found=sorted({p["kind"] for p in pages}),
        errors=errors,
    )
    return out


def rules_email_ok(address: str) -> bool:
    """アドレスとして使える形か（画像のファイル名などを除く）。"""
    from salesai import rules

    low = address.lower()
    if low.endswith((".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp")):
        return False
    return rules.is_valid_email(address)
