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
