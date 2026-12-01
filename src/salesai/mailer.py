"""メール送信（SMTP）。smtplib を読み込めるのはこのモジュールだけ（7章 検査#7）。

deliver() は rules.Clearance を引数に取る。固定ルールを通っていない下書きは送れない。
本文の末尾には必ず固定フッターを付ける（R-06）。試験モードでは外部へ接続しない（NFR-08）。
パスワード・宛先・本文はログに出さない（NFR-03）。
"""

from __future__ import annotations

import hashlib
import re
import smtplib
import ssl
from collections.abc import Callable
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from urllib.parse import quote

from salesai.rules import Clearance, email_domain


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int
    security: str  # ssl / starttls / plain
    username: str
    password: str = field(repr=False)
    timeout: float = 30.0


@dataclass(frozen=True)
class Composed:
    message: EmailMessage
    message_id: str
    body_hash: str


def compose(
    clearance: Clearance,
    *,
    from_addr: str,
    from_name: str,
    subject: str,
    body: str,
) -> Composed:
    """件名と本文から送信するメールを組み立てる。固定フッターは必ず末尾に付く。"""
    text = body.rstrip() + clearance.footer
    msg = EmailMessage()
    message_id = make_msgid(domain=email_domain(from_addr))
    msg["Message-ID"] = message_id
    msg["Date"] = formatdate(localtime=True)
    msg["From"] = formataddr((from_name, from_addr))
    msg["To"] = clearance.recipient
    msg["Subject"] = subject
    # 配信停止の受付先（固定フッターと同じアドレス）。メールソフトの「配信停止」ボタンにも使われる
    msg["List-Unsubscribe"] = f"<mailto:{from_addr}?subject={quote('配信停止')}>"
    msg.set_content(text, charset="utf-8")
    body_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return Composed(message=msg, message_id=message_id, body_hash=body_hash)


SmtpFactory = Callable[[SmtpConfig], smtplib.SMTP]


def _connect(config: SmtpConfig) -> smtplib.SMTP:
    if config.security == "ssl":
        return smtplib.SMTP_SSL(
            config.host, config.port, timeout=config.timeout, context=ssl.create_default_context()
        )
    client = smtplib.SMTP(config.host, config.port, timeout=config.timeout)
    if config.security == "starttls":
        client.starttls(context=ssl.create_default_context())
    return client


def deliver(
    clearance: Clearance,
    composed: Composed,
    config: SmtpConfig,
    *,
    dry_run: bool,
    smtp_factory: SmtpFactory | None = None,
) -> str:
    """メールを送り、Message-ID を返す。dry_run なら接続せずに返す。"""
    if not isinstance(clearance, Clearance) or clearance.channel != "email":
        raise PermissionError("メール送信の固定ルールの判定結果（Clearance）がありません")
    if composed.message["To"] != clearance.recipient:
        raise PermissionError("判定済みの宛先と、組み立てたメールの宛先が一致しません")
    if not str(composed.message.get_content()).endswith(clearance.footer):
        raise PermissionError("固定フッターが付いていません")
    if dry_run:
        return composed.message_id
    client = (smtp_factory or _connect)(config)
    try:
        if config.security != "plain" or config.password:
            client.login(config.username, config.password)
        client.send_message(composed.message)
    finally:
        try:
            client.quit()
        except smtplib.SMTPException:
            client.close()
    return composed.message_id


def check_connection(config: SmtpConfig, smtp_factory: SmtpFactory | None = None) -> None:
    """接続とログインだけを試す（初回セットアップの接続テスト）。失敗時は例外。"""
    client = (smtp_factory or _connect)(config)
    try:
        if config.security != "plain" or config.password:
            try:
                client.login(config.username, config.password)
            except smtplib.SMTPServerDisconnected as e:
                # Gmail は誤ったパスワードに対して、エラーを返さずに接続を切る。
                # 接続そのものはできているので、ログインを断られたものとして扱う
                raise smtplib.SMTPAuthenticationError(
                    535, b"server closed the connection during login"
                ) from e
    finally:
        try:
            client.quit()
        except smtplib.SMTPException:
            client.close()


# ---- 送信の失敗の分け方（#6） ---------------------------------------------------------------

_ADDR_RE = re.compile(r"<?[^\s<>@]+@[^\s<>@]+>?")
#: 宛先ごとの拒否でも、これを含むなら送信アドレス側の問題（評判・ポリシー・上限）とみなす
_ACCOUNT_HINTS = re.compile(r"(5\.7\.|4\.7\.|spam|policy|block|rate|limit|quota|reputation)", re.I)


def _response_text(code: int, message: bytes | str) -> str:
    text = message.decode("utf-8", "replace") if isinstance(message, bytes) else str(message)
    return f"{code} " + _ADDR_RE.sub("（アドレス）", " ".join(text.split()))[:160]


def failure_kind(exc: BaseException) -> str:
    """送信の失敗を分ける。

    recipient：その宛先だけの問題（存在しないアドレスなど）。宛先を停止リストに入れ、次へ進む。
    account：送信アドレス側の問題（ログイン・上限・評判による拒否）。そのアドレスは、その日は止める。
    connection：つながらない。今回の送信は、そのアドレスでは止める。
    other：それ以外。
    """
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        replies = list(exc.recipients.values())
        if replies and all(
            500 <= code < 600 and not _ACCOUNT_HINTS.search(_response_text(code, msg))
            for code, msg in replies
        ):
            return "recipient"
        return "account"
    if isinstance(exc, (smtplib.SMTPResponseException, smtplib.SMTPSenderRefused)):
        return "account"
    if isinstance(exc, OSError):  # 切断・タイムアウト・接続できない（smtplib の例外を含む）
        return "connection"
    return "other"


def describe_failure(exc: BaseException) -> str:
    """失敗の要点（宛先のアドレスは伏せる）。"""
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        replies = list(exc.recipients.values())
        return "宛先を断られました: " + " / ".join(_response_text(c, m) for c, m in replies)
    if isinstance(exc, smtplib.SMTPResponseException):
        return f"{type(exc).__name__}: " + _response_text(exc.smtp_code, exc.smtp_error)
    text = _ADDR_RE.sub("（アドレス）", " ".join(str(exc).split()))
    return f"{type(exc).__name__}: {text[:160]}"
