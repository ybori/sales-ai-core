"""最初からやり直す（設定のリセット）。管理画面から人だけが行う（AI 用のコマンドはない）。

消さないもの：停止リスト（配信停止・送らない相手）、送信の記録、返信の記録。
「断られた相手には二度と送らない」（特定電子メール法）を、リセットのあとも守るため。
送った記録のある送信アドレスと、その相手のリード・下書きも、記録のために残す。

実行の前に、DB の写しと営業の設定の写しを、作業フォルダの data/backups/ に控えとして取る。
控えから戻すこともできる（キーチェーンのパスワードは控えに入らないので、入れ直してもらう）。
"""

from __future__ import annotations

import re
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from salesai import accounts, credentials, settings, strategy
from salesai.clock import iso, system_clock
from salesai.db import audit
from salesai.errors import NotFoundError, ValidationError
from salesai.paths import Paths

#: 選べる範囲（画面の順）。"all" は全部
SCOPES: dict[str, str] = {
    "strategy": "営業の設定を見本に戻す",
    "sending": "送信の設定を消す",
    "leads": "リストと下書きを消す",
}
#: 確認のために入力してもらう言葉
CONFIRM_WORD = "リセット"
#: 控えの置き場所（data/ の下）と、残す数
BACKUP_DIR = "backups"
BACKUP_KEEP = 10

#: 送信の設定（送信者情報・上限・時間帯・自動送信・定期実行の時刻）
SENDING_KEYS = (
    "sender_name",
    "sender_company",
    "sender_address",
    "sender_contact",
    "sender_signature",
    "sender_title",
    "sender_url",
    "sender_phone",
    "signature_line",
    "signature_line_custom",
    "link_tracking",
    "tracked_domains",
    "daily_cap_forms",
    "daily_cap_total",
    "min_interval_seconds",
    "window_start",
    "window_end",
    "window_days",
    "test_mode",
    "auto_send",
    "routine_enabled",
    "schedule_night",
    "schedule_morning",
)
#: 全部をリセットするときに足す設定（はじめの準備・AI ツール・利用条件の同意）
ALL_KEYS = (
    "onboard_skipped",
    "onboard_mail",
    "onboard_nightly",
    "ai_tool",
    "ai_backup",
    "routine_schedule",
    "routine_registered_at",
    "terms_version",
    "terms_agreed_at",
)
#: リストを消すときに、まるごと消す記録（候補・外した会社・探し方・下調べ）
LIST_TABLES = ("lead_candidates", "lead_rejects", "search_log", "lead_prechecks")
_BACKUP_NAME_RE = re.compile(r"^reset-\d{8}-\d{6}(-\d+)?$")


def parse_scopes(values: list[str]) -> tuple[str, ...]:
    """画面で選んだ範囲。"all" はすべての範囲。"""
    chosen = set(values)
    if "all" in chosen:
        return ("all", *SCOPES)
    out = tuple(s for s in SCOPES if s in chosen)
    if not out:
        raise ValidationError("no_scope", "リセットする範囲を選んでください")
    return out


# ---- 消える数・残る数 ----------------------------------------------------------------


def _count(conn: sqlite3.Connection, sql: str) -> int:
    return int(conn.execute(sql).fetchone()[0] or 0)


#: 送った・返信を受けた記録のある送信アドレスと、送っていない下書き・リード（消してよい）の数
_USED_ACCOUNTS = (
    "SELECT account_id FROM sends WHERE account_id IS NOT NULL"
    " UNION SELECT account_id FROM replies WHERE account_id IS NOT NULL"
)
_COUNT_UNSENT_DRAFTS = "SELECT COUNT(*) FROM drafts WHERE id NOT IN (SELECT draft_id FROM sends)"
_COUNT_UNSENT_LEADS = (
    "SELECT COUNT(*) FROM leads WHERE id NOT IN"
    " (SELECT d.lead_id FROM drafts d JOIN sends s ON s.draft_id = d.id)"
)
_COUNT_USED_ACCOUNTS = (
    "SELECT COUNT(*) FROM accounts WHERE id IN"
    " (SELECT account_id FROM sends WHERE account_id IS NOT NULL"
    " UNION SELECT account_id FROM replies WHERE account_id IS NOT NULL)"
)


def preview(conn: sqlite3.Connection, paths: Paths) -> dict[str, Any]:
    """範囲ごとに、消える数と残る数。"""
    example = paths.profile_example / "strategy"
    changed = _strategy_differences(paths.strategy, example)
    return {
        "strategy": {"files": len(changed)},
        "sending": {
            "accounts": _count(conn, "SELECT COUNT(*) FROM accounts"),
            "kept_accounts": _count(conn, _COUNT_USED_ACCOUNTS),
            "sender": bool(
                settings.get(conn, "sender_company") or settings.get(conn, "sender_name")
            ),
        },
        "leads": {
            "leads": _count(conn, _COUNT_UNSENT_LEADS),
            "drafts": _count(conn, _COUNT_UNSENT_DRAFTS),
            "kept_leads": _count(conn, "SELECT COUNT(*) FROM leads")
            - _count(conn, _COUNT_UNSENT_LEADS),
        },
        "kept": {
            "suppressions": _count(conn, "SELECT COUNT(*) FROM suppressions"),
            "sends": _count(conn, "SELECT COUNT(*) FROM sends"),
            "replies": _count(conn, "SELECT COUNT(*) FROM replies"),
        },
    }


def _files(folder: Path) -> dict[str, bytes]:
    if not folder.is_dir():
        return {}
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def _strategy_differences(current: Path, example: Path) -> list[str]:
    a, b = _files(current), _files(example)
    return sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))


# ---- 控え ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Backup:
    name: str
    path: Path
    created_at: str


def backup_root(paths: Paths) -> Path:
    return paths.data / BACKUP_DIR


def make_backup(conn: sqlite3.Connection, paths: Paths, now: datetime | None = None) -> Backup:
    """DB の写しと、営業の設定（strategy/）の写しを取る。古い控えは BACKUP_KEEP 個まで残す。"""
    now = now or system_clock()
    base = f"reset-{now.strftime('%Y%m%d-%H%M%S')}"
    name, n = base, 1
    while (backup_root(paths) / name).exists():  # 同じ秒に2つ取るとき（リセットの直後に戻すなど）
        n += 1
        name = f"{base}-{n}"
    dest = backup_root(paths) / name
    dest.mkdir(parents=True)
    target = sqlite3.connect(dest / "salesai.db")
    try:
        conn.backup(target)
    finally:
        target.close()
    if paths.strategy.is_dir():
        shutil.copytree(paths.strategy, dest / "strategy")
    (dest / "created_at.txt").write_text(iso(now), encoding="utf-8")
    for old in list_backups(paths)[BACKUP_KEEP:]:
        shutil.rmtree(old.path, ignore_errors=True)
    return Backup(name, dest, iso(now))


def list_backups(paths: Paths) -> list[Backup]:
    """控えの一覧（新しい順）。"""
    root = backup_root(paths)
    if not root.is_dir():
        return []
    out = []
    for p in root.iterdir():
        if p.is_dir() and _BACKUP_NAME_RE.match(p.name) and (p / "salesai.db").is_file():
            stamp = p / "created_at.txt"
            created = stamp.read_text(encoding="utf-8").strip() if stamp.is_file() else ""
            out.append(Backup(p.name, p, created))
    return sorted(out, key=lambda b: (b.created_at, b.name), reverse=True)


def restore(conn: sqlite3.Connection, paths: Paths, name: str) -> Backup:
    """控えに戻す（DB と営業の設定）。戻す前の状態も、念のため控えに取る。"""
    found = next((b for b in list_backups(paths) if b.name == name), None)
    if found is None:
        raise NotFoundError("backup_not_found", "その控えはありません")
    make_backup(conn, paths)
    source = sqlite3.connect(found.path / "salesai.db")
    try:
        source.backup(conn)
    finally:
        source.close()
    saved = found.path / "strategy"
    if saved.is_dir():
        shutil.rmtree(paths.strategy, ignore_errors=True)
        shutil.copytree(saved, paths.strategy)
    audit(conn, "user", "reset.restore", name, "")
    return found


# ---- リセット ----------------------------------------------------------------------------


def _reset_strategy(conn: sqlite3.Connection, paths: Paths, now: datetime) -> int | None:
    """営業の設定を見本に戻し、新しい版にする（変更の履歴から元に戻せる）。"""
    example = paths.profile_example / "strategy"
    if not example.is_dir() or not _strategy_differences(paths.strategy, example):
        return None
    shutil.rmtree(paths.strategy, ignore_errors=True)
    shutil.copytree(example, paths.strategy)
    return strategy.commit(
        conn, paths.profile, paths.strategy, "最初からやり直す：見本に戻した", now, actor="user"
    )


def _reset_sending(conn: sqlite3.Connection, keys: tuple[str, ...]) -> dict[str, int]:
    """送信アドレスとパスワードを消し、送信の設定を初期値に戻す。"""
    used = {int(r[0]) for r in conn.execute(_USED_ACCOUNTS)}
    removed = kept = 0
    for acc in accounts.list_accounts(conn):
        credentials.delete_password(acc.address)
        if acc.id in used:
            # 送った記録のあるアドレスは、記録のために残す（止めて、パスワードだけ消す）
            accounts.set_enabled(conn, acc.id, False)
            kept += 1
        else:
            conn.execute("DELETE FROM accounts WHERE id = ?", (acc.id,))
            audit(conn, "user", "account.delete", acc.address, "リセット")
            removed += 1
    conn.execute(
        f"DELETE FROM settings WHERE key IN ({','.join('?' * len(keys))})",  # noqa: S608
        keys,
    )
    return {"accounts_removed": removed, "accounts_kept": kept}


def _reset_leads(conn: sqlite3.Connection) -> dict[str, int]:
    """送った記録のないリード・下書きと、候補などの記録を消す。"""
    drafts = _count(conn, _COUNT_UNSENT_DRAFTS)
    conn.execute("DELETE FROM drafts WHERE id NOT IN (SELECT draft_id FROM sends)")
    leads = _count(conn, _COUNT_UNSENT_LEADS)
    conn.execute(
        "DELETE FROM form_maps WHERE lead_id NOT IN"
        " (SELECT d.lead_id FROM drafts d JOIN sends s ON s.draft_id = d.id)"
    )
    conn.execute(
        "DELETE FROM leads WHERE id NOT IN"
        " (SELECT d.lead_id FROM drafts d JOIN sends s ON s.draft_id = d.id)"
    )
    for table in LIST_TABLES:
        conn.execute(f"DELETE FROM {table}")  # noqa: S608
    return {"leads_removed": leads, "drafts_removed": drafts}


def run(
    conn: sqlite3.Connection,
    paths: Paths,
    scopes: tuple[str, ...],
    confirm: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """控えを取ってから、選んだ範囲をリセットする。"""
    if confirm.strip() != CONFIRM_WORD:
        raise ValidationError(
            "confirm_required",
            "確認の言葉が違います",
            hint=f"消してよければ、欄に「{CONFIRM_WORD}」と入力してください",
        )
    now = now or system_clock()
    saved = make_backup(conn, paths, now)
    out: dict[str, Any] = {"backup": saved.name, "scopes": list(scopes)}
    # 途中で失敗しても、控え（saved）から戻せる
    if "strategy" in scopes:
        out["strategy_version"] = _reset_strategy(conn, paths, now)
    if "sending" in scopes:
        keys = SENDING_KEYS + (ALL_KEYS if "all" in scopes else ())
        out.update(_reset_sending(conn, keys))
    if "leads" in scopes:
        out.update(_reset_leads(conn))
    if "all" in scopes:
        conn.execute(
            "UPDATE strategy_proposals SET status = 'dismissed', decided_at = ?"
            " WHERE status = 'pending'",
            (iso(now),),
        )
    audit(conn, "user", "reset", ",".join(scopes), saved.name, now=now)
    return out
