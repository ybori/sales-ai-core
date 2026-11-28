"""SMTP / IMAP への接続確認（salesai doctor --network、初回セットアップの接続テスト）。"""

from __future__ import annotations

from salesai import credentials, inbox, mailer
from salesai.accounts import Account


def check_smtp(account: Account, password: str | None = None) -> tuple[bool, str]:
    pw = password if password is not None else credentials.get_password(account.address)
    if pw is None:
        return False, "パスワードがキーチェーンにありません"
    config = mailer.SmtpConfig(account.host, account.port, account.security, account.address, pw)
    try:
        mailer.check_connection(config)
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)[:200]}"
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
        return False, f"{type(e).__name__}: {str(e)[:200]}"
    return True, f"{account.imap_host}:{account.imap_port} に接続できました"
