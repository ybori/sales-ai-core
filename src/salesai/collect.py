"""リスト収集の効率化（調べる前の重複確認・外した会社の記録・候補の置き場・探し方の記録）。

- 調べる前に、そのドメインを登録済みか・外したか・候補にあるかを確かめる（同じ会社を調べ直さない）
- 外した会社は、ドメインと理由だけを残す（個人情報は残さない）
- 一覧ページなどからまとめて取った候補を置いておき、送れる枠が足りない分だけ確かめる
- 試した検索語・一覧ページと、そこから送信対象が何件できたかを残し、探し方を学ぶ
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from salesai.clock import iso, system_clock
from salesai.errors import ValidationError
from salesai.leads import SOURCE_KINDS, lead_key

MAX_REASON = 200


def _domain(value: str) -> str:
    value = value.strip()
    key = lead_key(value if "://" in value else f"https://{value}/")
    if not key:
        raise ValidationError("invalid_url", f"URL かドメインを入れてください: {value[:80]}")
    return key


def seen(conn: sqlite3.Connection, values: list[str]) -> dict[str, dict[str, str]]:
    """ドメインごとに、登録済み（lead）・外した（rejected）・候補（candidate）・新しい（new）を返す。"""
    out: dict[str, dict[str, str]] = {}
    for value in values:
        if not value.strip():
            continue
        d = _domain(value)
        row = conn.execute("SELECT eligibility FROM leads WHERE domain = ?", (d,)).fetchone()
        if row is not None:
            out[d] = {"state": "lead", "detail": str(row[0])}
            continue
        row = conn.execute("SELECT reason FROM lead_rejects WHERE domain = ?", (d,)).fetchone()
        if row is not None:
            out[d] = {"state": "rejected", "detail": str(row[0])}
            continue
        row = conn.execute("SELECT status FROM lead_candidates WHERE domain = ?", (d,)).fetchone()
        out[d] = (
            {"state": "candidate", "detail": str(row[0])}
            if row is not None
            else {"state": "new", "detail": ""}
        )
    return out


def reject(
    conn: sqlite3.Connection,
    url: str,
    reason: str,
    company: str = "",
    source_list: str = "",
    now: datetime | None = None,
) -> dict[str, str]:
    """調べて外した会社を記録する（ドメインと理由だけ）。"""
    reason = reason.strip()
    if not reason:
        raise ValidationError(
            "reason_required", "外した理由を書いてください（例「地域外」「連絡先なし」）"
        )
    d = _domain(url)
    stamp = iso(now or system_clock())
    with conn:
        conn.execute(
            "INSERT INTO lead_rejects(domain, company, reason, source_list, created_at)"
            " VALUES (?, ?, ?, ?, ?) ON CONFLICT(domain) DO UPDATE SET reason = excluded.reason",
            (d, company.strip()[:100], reason[:MAX_REASON], source_list.strip()[:300], stamp),
        )
        conn.execute("UPDATE lead_candidates SET status = 'checked' WHERE domain = ?", (d,))
    return {"domain": d, "reason": reason[:MAX_REASON]}


def add_candidates(
    conn: sqlite3.Connection, items: list[dict[str, Any]], now: datetime | None = None
) -> dict[str, int]:
    """候補をまとめて置く。登録済み・外した・置いてあるものは飛ばす。"""
    stamp = iso(now or system_clock())
    added = skipped = 0
    for obj in items:
        url = str(obj.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            raise ValidationError(
                "invalid_url", f"候補の url は http(s):// で始めてください: {url[:80]}"
            )
        kind = str(obj.get("source_kind") or "list")
        if kind not in SOURCE_KINDS:
            raise ValidationError(
                "invalid_source_kind", "source_kind は search・list・instagram です"
            )
        d = _domain(url)
        if seen(conn, [d])[d]["state"] != "new":
            skipped += 1
            continue
        with conn:
            conn.execute(
                "INSERT INTO lead_candidates(domain, company, url, source_kind, source_list,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    d,
                    str(obj.get("company") or "").strip()[:100],
                    url,
                    kind,
                    str(obj.get("source_list") or "").strip()[:300],
                    stamp,
                ),
            )
        added += 1
    return {"added": added, "skipped": skipped}


def list_candidates(conn: sqlite3.Connection, limit: int = 20) -> list[dict[str, Any]]:
    """まだ確かめていない候補（古い順）。"""
    return [
        dict(r)
        for r in conn.execute(
            "SELECT domain, company, url, source_kind, source_list, created_at"
            " FROM lead_candidates WHERE status = 'new' ORDER BY created_at, domain LIMIT ?",
            (limit,),
        )
    ]


def log_search(
    conn: sqlite3.Connection, query: str, kind: str, found: int, now: datetime | None = None
) -> None:
    """試した検索語・一覧ページと、新しく見つかった候補の数を残す。"""
    if kind not in SOURCE_KINDS or not kind:
        raise ValidationError("invalid_source_kind", "kind は search・list・instagram です")
    if not query.strip():
        raise ValidationError("query_required", "検索語か一覧ページの URL を書いてください")
    with conn:
        conn.execute(
            "INSERT INTO search_log(query, source_kind, found, created_at) VALUES (?, ?, ?, ?)",
            (query.strip()[:300], kind, max(int(found), 0), iso(now or system_clock())),
        )


def searches(conn: sqlite3.Connection, limit: int = 50) -> list[dict[str, Any]]:
    """試した探し方と、その成果（候補の数・送信対象になった数・営業したいの数）。新しい順。"""
    rows = conn.execute(
        "SELECT query, source_kind, MAX(created_at) AS last_at, SUM(found) AS found,"
        " COUNT(*) AS times FROM search_log GROUP BY query, source_kind"
        " ORDER BY last_at DESC LIMIT ?",
        (limit,),
    ).fetchall()
    out = []
    for r in rows:
        stats = conn.execute(
            "SELECT COUNT(*), SUM(eligibility = 'ok'), SUM(client_eval = 'want')"
            " FROM leads WHERE source_list = ?",
            (r["query"],),
        ).fetchone()
        out.append(
            {
                **dict(r),
                "leads": int(stats[0] or 0),
                "sendable": int(stats[1] or 0),
                "want": int(stats[2] or 0),
            }
        )
    return out


def by_source(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """探し方（一覧ページ・検索語）ごとの成果。営業したい率の高い順。"""
    rows = conn.execute(
        "SELECT source_kind, source_list, COUNT(*) AS leads, SUM(eligibility = 'ok') AS sendable,"
        " SUM(client_eval IS NOT NULL AND client_eval != '') AS evaluated,"
        " SUM(client_eval = 'want') AS want FROM leads WHERE source_list != ''"
        " GROUP BY source_kind, source_list"
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        evaluated = int(d["evaluated"] or 0)
        d["want_rate"] = (int(d["want"] or 0) / evaluated) if evaluated else None
        out.append(d)
    out.sort(key=lambda d: (d["want_rate"] or -1, d["sendable"] or 0), reverse=True)
    return out
