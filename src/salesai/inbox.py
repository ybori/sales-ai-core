"""返信の取り込み（IMAP）と分類。imaplib を読み込めるのはこのモジュールだけ（7章 検査#7）。

分類は4種類（FR-08）: reply / unsubscribe / bounce / auto。
停止を検知する語句は9章の仮の値「配信停止」「不要」「停止」。引用部分と固定フッターは除いて判定する。
"""

from __future__ import annotations

import contextlib
import email
import email.policy
import imaplib
import re
import ssl
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from email.message import EmailMessage
from email.utils import parseaddr

from salesai.rules import OPTOUT_LABEL, UNSUBSCRIBE_INSTRUCTION

UNSUBSCRIBE_WORDS = ("配信停止", "不要", "停止")

_BOUNCE_FROM = re.compile(r"(mailer-daemon|postmaster|mail delivery)", re.IGNORECASE)
_BOUNCE_SUBJECT = re.compile(
    r"(undeliver|delivery status notification|delivery failure|returned mail|"
    r"failure notice|mail delivery failed|配信不能|配送できません|送信できませんでした|返送)",
    re.IGNORECASE,
)
_AUTO_SUBJECT = re.compile(
    r"(自動返信|自動応答|不在|out of (the )?office|automatic reply|auto(matic)?[- ]?reply|^auto:)",
    re.IGNORECASE,
)
_QUOTE_START = re.compile(
    r"^(-{2,}\s*(original message|元のメッセージ)|.*wrote:\s*$|.*書きました[:：]\s*$|"
    r".*のメッセージ[:：]\s*$|From:\s|差出人[:：]|送信元[:：])",
    re.IGNORECASE,
)
_MSGID_RE = re.compile(r"<[^<>\s]+@[^<>\s]+>")


@dataclass(frozen=True)
class ImapConfig:
    host: str
    port: int
    security: str  # ssl / plain
    username: str
    password: str = field(repr=False)
    timeout: float = 30.0
    mailbox: str = "INBOX"


ImapFactory = Callable[[ImapConfig], imaplib.IMAP4]


def _connect(config: ImapConfig) -> imaplib.IMAP4:
    if config.security == "ssl":
        return imaplib.IMAP4_SSL(
            config.host,
            config.port,
            ssl_context=ssl.create_default_context(),
            timeout=config.timeout,
        )
    return imaplib.IMAP4(config.host, config.port, timeout=config.timeout)


def check_connection(config: ImapConfig, factory: ImapFactory | None = None) -> None:
    client = (factory or _connect)(config)
    try:
        client.login(config.username, config.password)
        client.select(config.mailbox, readonly=True)
    finally:
        with contextlib.suppress(imaplib.IMAP4.error, OSError):
            client.logout()


#: 1回に取り込む上限（受信箱が大きくても、新しい順にここまで）
MAX_FETCH = 500
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def imap_date(day: date) -> str:
    """IMAP の SINCE に使う日付（例 29-Nov-2026）。"""
    return f"{day.day}-{_MONTHS[day.month - 1]}-{day.year}"


def fetch_since(
    config: ImapConfig,
    last_uid: int,
    factory: ImapFactory | None = None,
    since: date | None = None,
) -> list[tuple[int, bytes]]:
    """UID が last_uid より大きいメールを (UID, 生データ) で返す。既読にはしない。

    初めて（last_uid が 0）のときは、since の日より前のメールを読まない（受信箱の全部を読まない）。
    多すぎるときは、新しい順に MAX_FETCH 通まで。
    """
    client = (factory or _connect)(config)
    out: list[tuple[int, bytes]] = []
    try:
        client.login(config.username, config.password)
        client.select(config.mailbox, readonly=True)
        if last_uid == 0 and since is not None:
            typ, data = client.uid("SEARCH", f"SINCE {imap_date(since)}")
        else:
            typ, data = client.uid("SEARCH", f"UID {last_uid + 1}:*")
        if typ != "OK":
            raise imaplib.IMAP4.error(f"UID SEARCH failed: {typ}")
        uids = sorted(int(u) for u in (data[0] or b"").split() if int(u) > last_uid)
        for uid in uids[-MAX_FETCH:]:
            typ, parts = client.uid("FETCH", str(uid), "(BODY.PEEK[])")
            if typ != "OK":
                continue
            for part in parts:
                if isinstance(part, tuple) and len(part) >= 2:
                    out.append((uid, bytes(part[1])))
                    break
    finally:
        with contextlib.suppress(imaplib.IMAP4.error, OSError):
            client.logout()
    return out


#: 迷惑メールのフォルダの名前（\\Junk の印がないサービス向け）
_JUNK_NAMES = re.compile(r"(spam|junk|迷惑)", re.IGNORECASE)
_LIST_RE = re.compile(r'\((?P<flags>[^)]*)\) "?(?P<sep>[^"]*)"? (?P<name>.+)$')


def _junk_folders(client: imaplib.IMAP4) -> list[str]:
    typ, data = client.list()
    if typ != "OK":
        return []
    out = []
    for line in data:
        text = line.decode("utf-8", "replace") if isinstance(line, bytes) else str(line)
        m = _LIST_RE.match(text)
        if not m:
            continue
        name = m.group("name").strip()
        if "\\Junk" in m.group("flags") or _JUNK_NAMES.search(name):
            out.append(name if name.startswith('"') else f'"{name}"')
    return out


def find_message(
    config: ImapConfig, message_id: str, factory: ImapFactory | None = None
) -> tuple[str, EmailMessage] | None:
    """Message-ID でメールを探し、（届いた場所 inbox / junk, ヘッダー）を返す。既読にはしない。"""
    client = (factory or _connect)(config)
    try:
        client.login(config.username, config.password)
        for folder, kind in [(config.mailbox, "inbox")] + [
            (f, "junk") for f in _junk_folders(client)
        ]:
            typ, _ = client.select(folder, readonly=True)
            if typ != "OK":
                continue
            typ, data = client.uid("SEARCH", "HEADER", "Message-ID", message_id)
            uids = (data[0] or b"").split() if typ == "OK" and data else []
            if not uids:
                continue
            typ, parts = client.uid("FETCH", uids[-1].decode(), "(BODY.PEEK[HEADER])")
            for part in parts if typ == "OK" else []:
                if isinstance(part, tuple) and len(part) >= 2:
                    return kind, parse(bytes(part[1]))
    finally:
        with contextlib.suppress(imaplib.IMAP4.error, OSError):
            client.logout()
    return None


_AUTH_RE = re.compile(r"\b(spf|dkim|dmarc)\s*=\s*([a-z]+)", re.IGNORECASE)


def auth_results(msg: EmailMessage) -> dict[str, str]:
    """受け取った側が付けた認証の判定（pass / fail / none など）。付いていなければ「unknown」。"""
    out: dict[str, str] = {}
    for header in ("Authentication-Results", "ARC-Authentication-Results"):
        for value in msg.get_all(header) or []:
            for name, verdict in _AUTH_RE.findall(str(value)):
                out.setdefault(name.lower(), verdict.lower())
    return {k: out.get(k, "unknown") for k in ("spf", "dkim", "dmarc")}


# ---- 解析と分類 ------------------------------------------------------------------------


def parse(raw: bytes) -> EmailMessage:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    if not isinstance(msg, EmailMessage):  # policy.default なら必ず EmailMessage
        raise TypeError("unexpected message type")
    return msg


def _text_body(msg: EmailMessage) -> str:
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        text = str(part.get_content())
    except (LookupError, UnicodeDecodeError):
        return ""
    if part.get_content_type() == "text/html":
        text = re.sub(r"<[^>]+>", " ", text)
    return text


def new_text(body: str) -> str:
    """引用部分と固定フッターを除いた、相手が新たに書いた部分。"""
    lines: list[str] = []
    for line in body.splitlines():
        stripped = line.strip()
        if _QUOTE_START.match(stripped):
            break
        if stripped.startswith(">") or stripped.startswith(OPTOUT_LABEL):
            continue
        lines.append(line)
    return "\n".join(lines).replace(UNSUBSCRIBE_INSTRUCTION, "")


def _is_bounce(msg: EmailMessage) -> bool:
    if msg.get_content_type() == "multipart/report":
        return True
    sender = str(msg.get("From", ""))
    return bool(_BOUNCE_FROM.search(sender) or _BOUNCE_SUBJECT.search(str(msg.get("Subject", ""))))


def _is_auto(msg: EmailMessage) -> bool:
    auto = str(msg.get("Auto-Submitted", "")).strip().lower()
    if auto and auto != "no":
        return True
    if msg.get("X-Autoreply") or msg.get("X-Autorespond") or msg.get("X-Auto-Response-Suppress"):
        return True
    if str(msg.get("Precedence", "")).strip().lower() in ("auto_reply", "bulk", "junk"):
        return True
    return bool(_AUTO_SUBJECT.search(_strip_re(str(msg.get("Subject", "")))))


def _strip_re(subject: str) -> str:
    return re.sub(r"^\s*((re|fwd?|aw|返信|転送)\s*[:：]\s*)+", "", subject, flags=re.IGNORECASE)


def classify(msg: EmailMessage) -> str:
    if _is_bounce(msg):
        return "bounce"
    if _is_auto(msg):
        return "auto"
    text = new_text(_text_body(msg)) + "\n" + _strip_re(str(msg.get("Subject", "")))
    if any(w in text for w in UNSUBSCRIBE_WORDS):
        return "unsubscribe"
    return "reply"


def referenced_ids(msg: EmailMessage, raw: bytes) -> list[str]:
    """このメールが参照している Message-ID。不達通知は本文中の元メールの ID も拾う。"""
    ids: list[str] = []
    for header in ("In-Reply-To", "References"):
        ids += _MSGID_RE.findall(str(msg.get(header, "")))
    if _is_bounce(msg):
        ids += _MSGID_RE.findall(raw.decode("utf-8", errors="replace"))
    own = str(msg.get("Message-ID", "")).strip()
    out: list[str] = []
    for i in ids:
        if i != own and i not in out:
            out.append(i)
    return out


def from_address(msg: EmailMessage) -> str:
    return parseaddr(str(msg.get("From", "")))[1].strip().lower()


def snippet(msg: EmailMessage, length: int = 120) -> str:
    text = re.sub(r"\s+", " ", new_text(_text_body(msg))).strip()
    return text[:length]
