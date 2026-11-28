"""SMTP / IMAP への接続確認（salesai doctor --network、初回セットアップの接続テスト）。"""

from __future__ import annotations

import socket
import ssl

from salesai import credentials, inbox, mailer
from salesai.accounts import Account

#: ログインを断られたときの説明の書き出し（画面で、サービスごとの対処を出すのに使う）
AUTH_FAILED = "ログインを断られました"


def explain(e: Exception) -> str:
    """接続の失敗を、テスターが次に何をすればよいか分かる文にする。元の例外名は括弧で残す。"""
    name = type(e).__name__
    text = str(e)
    low = text.lower()
    if name == "SMTPAuthenticationError" or "authentication" in low or "login" in low:
        why = (
            f"{AUTH_FAILED}。メールアドレスとパスワードを確認してください。"
            "Gmail・Google Workspace・iCloud などは、ふだんのパスワードではなく、"
            "2段階認証をオンにしてから作る専用のパスワード（アプリパスワード）が必要です"
        )
    elif "starttls" in low:
        why = (
            "サーバーが STARTTLS に対応していません。"
            "「暗号化」を SSL にするか、ポート番号を確認してください"
        )
    elif isinstance(e, ssl.SSLError) or "ssl" in low or "wrong version number" in low:
        why = (
            "暗号化の方式がサーバーと合っていません。"
            "「暗号化」とポート番号（SSL は 465、STARTTLS は 587）を確認してください"
        )
    elif isinstance(e, socket.gaierror):
        why = "サーバーが見つかりません。ホスト名を確認してください"
    elif isinstance(e, ConnectionRefusedError):
        why = "サーバーに接続を断られました。ホスト名とポート番号を確認してください"
    elif isinstance(e, TimeoutError):
        why = (
            "サーバーから応答がありません。"
            "ホスト名・ポート番号と、ネットワークの接続を確認してください"
        )
    elif isinstance(e, OSError):
        why = (
            "サーバーに接続できませんでした。"
            "ホスト名・ポート番号と、ネットワークの接続を確認してください"
        )
    else:
        why = "接続できませんでした。設定を確認してください"
    return f"{why}（{name}: {text[:160]}）"


def check_smtp(account: Account, password: str | None = None) -> tuple[bool, str]:
    pw = password if password is not None else credentials.get_password(account.address)
    if pw is None:
        return False, "パスワードがキーチェーンにありません"
    config = mailer.SmtpConfig(account.host, account.port, account.security, account.address, pw)
    try:
        mailer.check_connection(config)
    except Exception as e:
        return False, explain(e)
    return True, f"{account.host}:{account.port} に接続できました"


def check_imap(account: Account, password: str | None = None) -> tuple[bool, str]:
    pw = password if password is not None else credentials.get_password(account.address)
    if pw is None:
        return False, "パスワードがキーチェーンにありません"
    config = inbox.ImapConfig(
        account.imap_host, account.imap_port, account.imap_security, account.address, pw
    )
    try:
        inbox.check_connection(config)
    except Exception as e:
        return False, explain(e)
    return True, f"{account.imap_host}:{account.imap_port} に接続できました"
