"""診断ファイルの書き出し（FR-13）。宛先・本文・パスワードを含めない（T-15）。"""

from __future__ import annotations

import hashlib
import json
import platform
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from salesai import __version__, db
from salesai import settings as settings_mod
from salesai.clock import iso, system_clock

_EMAIL_RE = re.compile(r"[^\s@<>\"']+@[^\s@<>\"']+")
_URL_RE = re.compile(r"https?://\S+")
#: 送信者情報などの自由記述は値を伏せる。数値や時刻の設定はそのまま残す
_KEEP_SETTINGS = {
    "daily_cap_total",
    "min_interval_seconds",
    "window_start",
    "window_end",
    "window_days",
    "timezone",
    "test_mode",
    "strategy_version",
}


def mask(text: str) -> str:
    text = _EMAIL_RE.sub("<email>", text)
    return _URL_RE.sub("<url>", text)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:10]


def collect(conn: sqlite3.Connection, doctor: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    counts = {
        t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: S608
        for t in (
            "leads",
            "drafts",
            "sends",
            "accounts",
            "replies",
            "suppressions",
            "strategy_versions",
            "audit_log",
        )
    }
    group = {
        "drafts_by_status": dict(
            conn.execute("SELECT status, COUNT(*) FROM drafts GROUP BY status").fetchall()
        ),
        "sends_by_result": dict(
            conn.execute("SELECT result, COUNT(*) FROM sends GROUP BY result").fetchall()
        ),
        "leads_by_eligibility": dict(
            conn.execute("SELECT eligibility, COUNT(*) FROM leads GROUP BY eligibility").fetchall()
        ),
    }
    settings = {}
    for k, v in settings_mod.get_all(conn).items():
        settings[k] = (
            v
            if k in _KEEP_SETTINGS or k.startswith("imap_last_uid")
            else ("(設定済み)" if v else "(未設定)")
        )
    accounts = [
        {
            "id": r["id"],
            "address": f"<account:{_hash(r['address'])}>",
            "kind": r["kind"],
            "host": r["host"],
            "port": r["port"],
            "security": r["security"],
            "imap_host": r["imap_host"],
            "daily_cap": r["daily_cap"],
            "enabled": r["enabled"],
        }
        for r in conn.execute("SELECT * FROM accounts")
    ]
    sends = [
        {
            "id": r["id"],
            "draft_id": r["draft_id"],
            "account_id": r["account_id"],
            "result": r["result"],
            "error": mask(r["error"] or ""),
            "dry_run": r["dry_run"],
            "strategy_version": r["strategy_version"],
            "sent_at": r["sent_at"],
        }
        for r in conn.execute("SELECT * FROM sends ORDER BY id DESC LIMIT 500")
    ]
    audit = [
        {
            "actor": r["actor"],
            "action": r["action"],
            "target": mask(r["target"])[:80]
            if not r["action"].startswith(("lead.", "account."))
            else f"<{_hash(r['target'])}>",
            "detail": mask(r["detail"])[:200]
            if r["action"].startswith(("setting.", "send.", "strategy.", "replies."))
            and not r["target"].startswith("sender_")
            else "",
            "created_at": r["created_at"],
        }
        for r in conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 500")
    ]
    return {
        "generated_at": iso(system_clock()),
        "salesai_version": __version__,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "schema_version": db.current_version(conn),
        "counts": counts,
        **group,
        "settings": settings,
        "accounts": accounts,
        "recent_sends": sends,
        "recent_audit": audit,
        "doctor": doctor or [],
    }


def write(
    conn: sqlite3.Connection,
    out_dir: Path,
    doctor: list[dict[str, Any]] | None = None,
    now: datetime | None = None,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = (now or system_clock()).strftime("%Y%m%d-%H%M%S")
    path = out_dir / f"salesai-diagnostics-{stamp}.json"
    data = collect(conn, doctor)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return path
