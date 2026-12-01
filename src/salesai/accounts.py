"""送信アカウント（accounts テーブル）。パスワードは credentials（キーチェーン）にだけ入る。"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from salesai import credentials, rules
from salesai.clock import iso, parse_iso, system_clock
from salesai.db import audit
from salesai.errors import NotFoundError, ValidationError

GMAIL_DEFAULTS: dict[str, str | int] = {
    "host": "smtp.gmail.com",
    "port": 465,
    "security": "ssl",
    "imap_host": "imap.gmail.com",
    "imap_port": 993,
    "imap_security": "ssl",
}


@dataclass(frozen=True)
class Account:
    id: int
    address: str
    kind: str
    host: str
    port: int
    security: str
    imap_host: str
    imap_port: int
    imap_security: str
    daily_cap: int
    warmup_stage: int
    enabled: bool
    created_at: datetime
    paused_reason: str = ""
    paused_until: datetime | None = None
    health_since: datetime | None = None

    def paused_at(self, now: datetime) -> bool:
        """届き方の問題で止めているか（期限つきなら、その時刻を過ぎれば止めていない）。"""
        return bool(self.paused_reason) and (self.paused_until is None or now < self.paused_until)

    def warmup_stage_at(self, now: datetime) -> int:
        """登録からの日数による慣らし段階と、保存された段階の大きい方。"""
        age = (now - self.created_at).days
        return max(self.warmup_stage, rules.warmup_stage_for_age(age))

    def public_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "address": self.address,
            "kind": self.kind,
            "host": self.host,
            "port": self.port,
            "security": self.security,
            "imap_host": self.imap_host,
            "imap_port": self.imap_port,
            "daily_cap": self.daily_cap,
            "enabled": self.enabled,
            "paused_reason": self.paused_reason,
            "paused_until": iso(self.paused_until) if self.paused_until else None,
        }


def _row(r: sqlite3.Row) -> Account:
    return Account(
        id=r["id"],
        address=r["address"],
        kind=r["kind"],
        host=r["host"],
        port=r["port"],
        security=r["security"],
        imap_host=r["imap_host"],
        imap_port=r["imap_port"],
        imap_security=r["imap_security"],
        daily_cap=r["daily_cap"],
        warmup_stage=r["warmup_stage"],
        enabled=bool(r["enabled"]),
        created_at=parse_iso(r["created_at"]),
        paused_reason=r["paused_reason"],
        paused_until=parse_iso(r["paused_until"]) if r["paused_until"] else None,
        health_since=parse_iso(r["health_since"]) if r["health_since"] else None,
    )


def list_accounts(conn: sqlite3.Connection, enabled_only: bool = False) -> list[Account]:
    sql = "SELECT * FROM accounts"
    if enabled_only:
        sql += " WHERE enabled = 1"
    return [_row(r) for r in conn.execute(sql + " ORDER BY id")]


def get_account(conn: sqlite3.Connection, account_id: int) -> Account:
    r = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if r is None:
        raise NotFoundError("account_not_found", f"送信アドレス id={account_id} はありません")
    return _row(r)


def _validate_cap(daily_cap: int) -> int:
    if not 0 <= daily_cap <= rules.HARD_MAX_PER_ACCOUNT:
        raise ValidationError(
            "cap_exceeds_max",
            f"1アドレスの1日上限は 0〜{rules.HARD_MAX_PER_ACCOUNT} 通の範囲で設定してください",
            hint="上限はコード上の最大値を超えられません（固定ルール R-04）",
        )
    return daily_cap


def add_account(
    conn: sqlite3.Connection,
    *,
    address: str,
    password: str,
    kind: str = "smtp",
    host: str = "",
    port: int = 0,
    security: str = "",
    imap_host: str = "",
    imap_port: int = 0,
    imap_security: str = "",
    daily_cap: int = rules.HARD_MAX_PER_ACCOUNT,
    now: datetime | None = None,
    actor: str = "user",
) -> Account:
    address = address.strip().lower()
    if not rules.is_valid_email(address):
        raise ValidationError("invalid_email", f"メールアドレスの形式が不正です: {address}")
    if kind not in ("gmail", "smtp"):
        raise ValidationError("invalid_kind", "種類は gmail か smtp です")
    password = normalize_password(kind, password)
    if not password:
        raise ValidationError(
            "password_required", "パスワード（アプリパスワード）を入力してください"
        )
    if kind == "gmail":
        host = host or str(GMAIL_DEFAULTS["host"])
        port = port or int(str(GMAIL_DEFAULTS["port"]))
        security = security or str(GMAIL_DEFAULTS["security"])
        imap_host = imap_host or str(GMAIL_DEFAULTS["imap_host"])
        imap_port = imap_port or int(str(GMAIL_DEFAULTS["imap_port"]))
        imap_security = imap_security or str(GMAIL_DEFAULTS["imap_security"])
    if not host or not port:
        raise ValidationError("smtp_required", "SMTP のホストとポートを入力してください")
    security = security or ("ssl" if port == 465 else "starttls")
    imap_security = imap_security or "ssl"
    imap_port = imap_port or 993
    if security not in ("ssl", "starttls", "plain") or imap_security not in ("ssl", "plain"):
        raise ValidationError("invalid_security", "暗号化方式は ssl / starttls / plain です")
    _validate_cap(daily_cap)
    if conn.execute("SELECT 1 FROM accounts WHERE address = ?", (address,)).fetchone():
        raise ValidationError("duplicate_account", f"{address} はすでに登録されています")
    stamp = now or system_clock()
    credentials.set_password(address, password)
    cur = conn.execute(
        "INSERT INTO accounts(address, kind, host, port, security, imap_host, imap_port,"
        " imap_security, daily_cap, warmup_stage, enabled, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 1, ?)",
        (
            address,
            kind,
            host,
            port,
            security,
            imap_host,
            imap_port,
            imap_security,
            daily_cap,
            iso(stamp),
        ),
    )
    audit(conn, actor, "account.add", address, now=stamp)
    return get_account(conn, int(cur.lastrowid or 0))


def normalize_password(kind: str, password: str) -> str:
    """Gmail のアプリパスワードは「abcd efgh ijkl mnop」と空白入りで表示されるので、空白を除く。"""
    if kind == "gmail":
        return "".join(password.split())
    return password


_UPDATABLE = {"host", "port", "security", "imap_host", "imap_port", "imap_security", "daily_cap"}


def update_account(
    conn: sqlite3.Connection,
    account_id: int,
    *,
    password: str | None = None,
    actor: str = "user",
    **fields: object,
) -> Account:
    acc = get_account(conn, account_id)
    unknown = set(fields) - _UPDATABLE
    if unknown:
        raise ValidationError("unknown_field", f"変更できない項目です: {sorted(unknown)}")
    if "daily_cap" in fields:
        _validate_cap(int(str(fields["daily_cap"])))
    for key, value in fields.items():
        conn.execute(f"UPDATE accounts SET {key} = ? WHERE id = ?", (value, account_id))  # noqa: S608
    password = normalize_password(acc.kind, password) if password else password
    if password:
        credentials.set_password(acc.address, password)
    changed = sorted(fields) + (["password"] if password else [])
    audit(conn, actor, "account.update", acc.address, ",".join(changed))
    return get_account(conn, account_id)


def set_enabled(
    conn: sqlite3.Connection, account_id: int, enabled: bool, actor: str = "user"
) -> Account:
    acc = get_account(conn, account_id)
    conn.execute("UPDATE accounts SET enabled = ? WHERE id = ?", (int(enabled), account_id))
    audit(conn, actor, "account.enable" if enabled else "account.disable", acc.address)
    return get_account(conn, account_id)


def pause(
    conn: sqlite3.Connection,
    account_id: int,
    reason: str,
    until: datetime | None = None,
    now: datetime | None = None,
    actor: str = "system",
) -> Account:
    """送信アドレスを止める（until まで。None なら、人が再開するまで）。"""
    acc = get_account(conn, account_id)
    conn.execute(
        "UPDATE accounts SET paused_reason = ?, paused_until = ? WHERE id = ?",
        (reason, iso(until) if until else None, account_id),
    )
    audit(conn, actor, "account.pause", acc.address, reason, now=now)
    return get_account(conn, account_id)


def resume(
    conn: sqlite3.Connection, account_id: int, now: datetime | None = None, actor: str = "user"
) -> Account:
    """止めた送信アドレスを再開する。届かなかった割合は、ここから数え直す。"""
    acc = get_account(conn, account_id)
    stamp = now or system_clock()
    conn.execute(
        "UPDATE accounts SET paused_reason = '', paused_until = NULL, health_since = ?"
        " WHERE id = ?",
        (iso(stamp), account_id),
    )
    audit(conn, actor, "account.resume", acc.address, now=stamp)
    return get_account(conn, account_id)
