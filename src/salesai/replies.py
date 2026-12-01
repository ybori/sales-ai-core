"""salesai replies sync の本体：返信を送信記録に紐づけ、分類し、停止リストを更新する（FR-08）。"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from salesai import accounts as accounts_mod
from salesai import credentials, inbox, rules, settings
from salesai.clock import iso, parse_iso, system_clock
from salesai.db import audit


@dataclass
class SyncResult:
    fetched: int = 0
    counts: dict[str, int] = field(default_factory=dict)
    unsubscribed: list[str] = field(default_factory=list)
    needs_attention: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "fetched": self.fetched,
            "counts": self.counts,
            "unsubscribed": len(self.unsubscribed),
            "needs_attention": self.needs_attention,
            "errors": self.errors,
        }


def add_suppression(
    conn: sqlite3.Connection,
    value: str,
    kind: str,
    reason: str,
    actor: str = "system",
    now: datetime | None = None,
) -> bool:
    value = value.strip().lower()
    if kind not in ("email", "domain") or not value:
        return False
    cur = conn.execute(
        "INSERT OR IGNORE INTO suppressions(value, kind, reason, created_at) VALUES (?, ?, ?, ?)",
        (value, kind, reason, iso(now or system_clock())),
    )
    if cur.rowcount:
        audit(
            conn,
            actor,
            "suppression.add",
            f"{kind}:{value}" if actor != "system" else kind,
            reason,
            now=now,
        )
    return bool(cur.rowcount)


def _match_send(conn: sqlite3.Connection, ids: list[str], sender_addr: str) -> sqlite3.Row | None:
    for mid in ids:
        row = conn.execute(
            "SELECT s.*, l.email AS lead_email FROM sends s JOIN drafts d ON d.id = s.draft_id"
            " JOIN leads l ON l.id = d.lead_id WHERE s.message_id = ?",
            (mid,),
        ).fetchone()
        if row is not None:
            return row  # type: ignore[no-any-return]
    if sender_addr:
        row = conn.execute(
            "SELECT s.*, l.email AS lead_email FROM sends s JOIN drafts d ON d.id = s.draft_id"
            " JOIN leads l ON l.id = d.lead_id WHERE s.result = 'sent' AND"
            " (lower(l.email) = ? OR s.recipient_domain = ?) ORDER BY s.id DESC LIMIT 1",
            (sender_addr, rules.email_domain(sender_addr)),
        ).fetchone()
        return row  # type: ignore[no-any-return]
    return None


def ingest(
    conn: sqlite3.Connection, account_id: int, uid: int, raw: bytes, now: datetime | None = None
) -> str | None:
    """1通を取り込む。すでに取り込んだものは None。分類を返す。"""
    msg = inbox.parse(raw)
    kind = inbox.classify(msg)
    sender_addr = inbox.from_address(msg)
    send = _match_send(conn, inbox.referenced_ids(msg, raw), sender_addr)
    if send is None and kind in ("reply", "unsubscribe", "auto"):
        # 営業の送信と関係のないメールは記録しない（受信箱の他のメールを溜めない）
        return None
    if send is None and kind == "bounce":
        return None
    stamp = now or system_clock()
    cur = conn.execute(
        "INSERT OR IGNORE INTO replies(send_id, account_id, imap_uid, kind, snippet, received_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (send["id"] if send else None, account_id, str(uid), kind, inbox.snippet(msg), iso(stamp)),
    )
    if not cur.rowcount:
        return None
    if kind == "unsubscribe":
        add_suppression(conn, sender_addr, "email", "配信停止の返信", now=now)
        if send is not None and send["lead_email"]:
            add_suppression(conn, str(send["lead_email"]), "email", "配信停止の返信", now=now)
    elif kind == "bounce" and send is not None and send["lead_email"]:
        add_suppression(conn, str(send["lead_email"]), "email", "不達", now=now)
    return kind


def sync(
    conn: sqlite3.Connection,
    *,
    factory: inbox.ImapFactory | None = None,
    password_lookup: Any = credentials.get_password,
    now: datetime | None = None,
) -> SyncResult:
    result = SyncResult()
    counts: dict[str, int] = {"reply": 0, "unsubscribe": 0, "bounce": 0, "auto": 0}
    for acc in accounts_mod.list_accounts(conn, enabled_only=True):
        if not acc.imap_host:
            continue
        password = password_lookup(acc.address)
        if password is None:
            result.errors.append(f"{acc.address}: パスワードがキーチェーンにありません")
            continue
        key = f"imap_last_uid:{acc.id}"
        last = int(_get_raw(conn, key) or 0)
        # 営業の送信への返信だけを取り込むので、送るまでは受信箱を読まない。
        # 初めてのときは、最初に送った日の前日より前のメールは読まない（受信箱の全部を読まない）
        first = conn.execute(
            "SELECT MIN(sent_at) FROM sends WHERE account_id = ? AND result = 'sent'",
            (acc.id,),
        ).fetchone()[0]
        if not first:
            continue
        since = (parse_iso(str(first)) - timedelta(days=1)).date()
        config = inbox.ImapConfig(
            acc.imap_host, acc.imap_port, acc.imap_security, acc.address, password
        )
        try:
            messages = inbox.fetch_since(config, last, factory=factory, since=since)
        except Exception as e:
            result.errors.append(f"{acc.address}: {type(e).__name__}: {str(e)[:200]}")
            continue
        bounced = False
        for uid, raw in messages:
            result.fetched += 1
            kind = ingest(conn, acc.id, uid, raw, now=now)
            if kind:
                counts[kind] += 1
                bounced = bounced or kind == "bounce"
                if kind == "unsubscribe":
                    result.unsubscribed.append(inbox.from_address(inbox.parse(raw)))
            last = max(last, uid)
        _set_raw(conn, key, str(last))
        if bounced:
            # 届かなかった割合が高ければ、このアドレスを止める（#6）
            from salesai import deliverability

            deliverability.check_health(conn, acc.id, now)
    result.counts = counts
    result.needs_attention = [
        dict(r)
        for r in conn.execute(
            "SELECT r.id, r.kind, r.snippet, r.received_at, l.company FROM replies r"
            " LEFT JOIN sends s ON s.id = r.send_id LEFT JOIN drafts d ON d.id = s.draft_id"
            " LEFT JOIN leads l ON l.id = d.lead_id WHERE r.kind = 'reply'"
            " ORDER BY r.id DESC LIMIT 20"
        )
    ]
    audit(conn, "system", "replies.sync", "", str(counts), now=now)
    return result


def _get_raw(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return None if row is None else str(row["value"])


def _set_raw(conn: sqlite3.Connection, key: str, value: str) -> None:
    # imap_last_uid は内部の記録なので settings.set_value の検証を通さない
    _ = settings  # 依存を明示
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = ?",
        (key, value, value),
    )
