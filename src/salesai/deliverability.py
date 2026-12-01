"""届き方の見張り（#6）。

- 届かなかった割合：送信アドレスごとに、直近の送信のうち届かなかった（不達の通知・送信時の宛先拒否）
  割合を数え、高ければ注意し、もっと高ければ、そのアドレスを止める（人が再開するまで）。
  しきい値は rules.bounce_verdict（固定ルール）。
- 送信ドメインの認証：自分宛てのテスト送信で届いたメールに付いた判定（SPF・DKIM・DMARC）を読む。
  使う通信は、いつもの IMAP だけ（新しい通信先を足さない。NFR-02）。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from salesai import accounts as accounts_mod
from salesai import credentials, inbox, rules
from salesai.clock import iso, system_clock
from salesai.errors import SalesAIError

#: 送信時に宛先を断られた送信の記録（sends.error）の頭に付ける目印。届かなかった数に入れる
RECIPIENT_REFUSED = "宛先不達："


def bounce_stats(conn: sqlite3.Connection, account: accounts_mod.Account) -> tuple[int, int]:
    """（直近の送信数, そのうち届かなかった数）。人が再開したあとの送信だけを数える。"""
    since = iso(account.health_since) if account.health_since else ""
    rows = conn.execute(
        "SELECT s.result, s.error,"
        " EXISTS(SELECT 1 FROM replies r WHERE r.send_id = s.id AND r.kind = 'bounce') AS bounced"
        " FROM sends s WHERE s.account_id = ? AND s.channel = 'email' AND s.dry_run = 0"
        " AND s.sent_at > ? AND (s.result = 'sent' OR (s.result = 'failed' AND s.error LIKE ?))"
        " ORDER BY s.sent_at DESC, s.id DESC LIMIT ?",
        (account.id, since, RECIPIENT_REFUSED + "%", rules.BOUNCE_WINDOW),
    ).fetchall()
    bounced = sum(1 for r in rows if r["result"] == "failed" or r["bounced"])
    return len(rows), bounced


def health(conn: sqlite3.Connection, account: accounts_mod.Account) -> dict[str, Any]:
    sent, bounced = bounce_stats(conn, account)
    return {
        "sent": sent,
        "bounced": bounced,
        "rate": round(bounced / sent * 100, 1) if sent else 0.0,
        "verdict": rules.bounce_verdict(sent, bounced),
    }


def check_health(
    conn: sqlite3.Connection, account_id: int, now: datetime | None = None
) -> dict[str, Any]:
    """届かなかった割合を確かめ、止める段階なら、そのアドレスを止める（人が再開するまで）。"""
    account = accounts_mod.get_account(conn, account_id)
    h = health(conn, account)
    stamp = now or system_clock()
    if h["verdict"] == "stop" and not (account.paused_reason and account.paused_until is None):
        accounts_mod.pause(
            conn,
            account.id,
            f"届かなかった割合が高いため止めました（直近 {h['sent']} 通のうち {h['bounced']} 通）。"
            "宛先の集め方を見直してから再開してください",
            until=None,
            now=stamp,
        )
    return h


# ---- 送信ドメインの認証（テスト送信で確かめる） -------------------------------------------

SELF_TEST_ACTION = "account.self_test"

AUTH_ADVICE = {
    "spf": "送信に使うドメインの DNS に SPF（v=spf1 で始まる TXT）を設定します。"
    "Google なら include:_spf.google.com、"
    "Microsoft 365 なら include:spf.protection.outlook.com を入れます",
    "dkim": "メールサービスの管理画面で DKIM（電子署名）を有効にし、表示される値を DNS に足します",
    "dmarc": "DNS に _dmarc という名前の TXT で「v=DMARC1; p=none」を足します",
}


def last_self_test_id(conn: sqlite3.Connection, account_id: int) -> str:
    row = conn.execute(
        "SELECT detail FROM audit_log WHERE action = ? AND target = ? AND detail != ''"
        " ORDER BY id DESC LIMIT 1",
        (SELF_TEST_ACTION, str(account_id)),
    ).fetchone()
    return str(row["detail"]) if row else ""


def check_auth(
    conn: sqlite3.Connection,
    account_id: int,
    *,
    password_lookup: Any = credentials.get_password,
    factory: inbox.ImapFactory | None = None,
) -> dict[str, Any]:
    """いちばん新しいテスト送信のメールを受信箱から探す。

    SPF・DKIM・DMARC の判定と、届いた場所（受信トレイか迷惑メールか）を返す。
    """
    account = accounts_mod.get_account(conn, account_id)
    message_id = last_self_test_id(conn, account_id)
    if not message_id:
        raise SalesAIError(
            "self_test_missing",
            "まだテストメールを送っていません",
            hint="先に「自分宛てにテスト送信」を押し、1分ほど待ってから確かめてください",
        )
    if not account.imap_host:
        raise SalesAIError(
            "imap_missing",
            "受信（IMAP）の設定がないので、届いたメールを読めません",
            hint="設定の送信アドレスで、受信の設定を入れてください",
        )
    password = password_lookup(account.address)
    if password is None:
        raise SalesAIError(
            "password_missing",
            f"{account.address} のパスワードがキーチェーンにありません",
            hint="管理画面の「設定」で、このアドレスのパスワードを登録し直してください",
        )
    config = inbox.ImapConfig(
        account.imap_host, account.imap_port, account.imap_security, account.address, password
    )
    try:
        found = inbox.find_message(config, message_id, factory)
    except Exception as e:
        raise SalesAIError(
            "imap_failed",
            "受信箱を読めませんでした",
            hint="接続テストで受信（IMAP）が通るか確かめてください",
        ) from e
    if found is None:
        return {"found": False}
    folder, msg = found
    results = inbox.auth_results(msg)
    return {
        "found": True,
        "folder": folder,
        "results": results,
        "advice": {k: AUTH_ADVICE[k] for k, v in results.items() if v != "pass"},
    }
