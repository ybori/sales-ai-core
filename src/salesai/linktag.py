"""営業メールのリンクに、アクセス解析用の目印（UTM パラメータ）を付ける。

本文にある、クライアント自身のサイトへのリンクにだけ付ける（署名には付けない）。目印を付けたリンクから来た人の数は、
クライアントのサイトのアクセス解析（Google アナリティクスなど）で見る。
営業AI 自身は外部と通信しない（クリックを数えるサーバーは持たない）。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from salesai.rules import SHARED_MAIL_DOMAINS

#: 付ける目印（アクセス解析では「参照元 / メディア」が salesai / email として出る）
PARAMS = {"utm_source": "salesai", "utm_medium": "email", "utm_campaign": "sales-outreach"}
#: 本文の中の URL（全角の句読点・かっこで終わる）
_URL_RE = re.compile(r"https?://[^\s<>\"'、。，．（）「」『』【】〈〉《》]+")
#: URL の末尾に付いていたら、URL に含めない文字
_TRAILING = ".,;:!?)]}'\""
_HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9-]{1,63}\.)+[a-z]{2,63}$")
MAX_DOMAINS = 10


def parse_domains(value: str) -> tuple[str, ...]:
    """設定の「対象のドメイン」（カンマ・空白・改行区切り）を、ホスト名の並びにする。

    「https://www.example.jp/」のように URL で書かれていても、ホスト名だけを取り出す。
    ホスト名として読めないものがあれば ValueError。
    """
    out: list[str] = []
    for raw in re.split(r"[,\s、，]+", value.strip()):
        if not raw:
            continue
        host = (urlsplit(raw).hostname if "://" in raw else raw.split("/")[0]) or ""
        host = host.lower().removeprefix("www.").strip(".")
        if not _HOST_RE.match(host):
            raise ValueError(f"「{raw}」はドメインとして読めません（例: example.co.jp）")
        if host not in out:
            out.append(host)
    if len(out) > MAX_DOMAINS:
        raise ValueError(f"ドメインは {MAX_DOMAINS} 個までにしてください")
    return tuple(out)


def default_domains(addresses: Iterable[str]) -> tuple[str, ...]:
    """設定がないときの対象：送信アドレスのドメイン（Gmail などの共用のドメインは除く）。"""
    out: list[str] = []
    for addr in addresses:
        domain = addr.rpartition("@")[2].lower().strip()
        if domain and domain not in SHARED_MAIL_DOMAINS and domain not in out:
            out.append(domain)
    return tuple(out)


def _matches(host: str, domains: Iterable[str]) -> bool:
    host = host.lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in domains)


def tag_url(url: str, domains: Iterable[str]) -> str:
    """対象のドメインへの URL に目印を付ける。すでに utm_ が付いていれば変えない。"""
    parts = urlsplit(url)
    if not parts.hostname or not _matches(parts.hostname, domains):
        return url
    query = parse_qsl(parts.query, keep_blank_values=True)
    if any(k.lower().startswith("utm_") for k, _ in query):
        return url
    new_query = urlencode([*query, *PARAMS.items()])
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", new_query, parts.fragment))


def tag_links(text: str, domains: Iterable[str]) -> str:
    """本文の中の、対象のドメインへのリンクすべてに目印を付ける。"""
    targets = tuple(domains)
    if not targets or not text:
        return text

    def repl(m: re.Match[str]) -> str:
        url = m.group(0)
        tail = ""
        while url and url[-1] in _TRAILING:
            tail = url[-1] + tail
            url = url[:-1]
        return tag_url(url, targets) + tail

    return _URL_RE.sub(repl, text)
