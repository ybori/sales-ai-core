"""集計（FR-09）。送信数、返信数、停止数、不達数、自動応答数、エラー数を切り口別に返す。

切り口: industry（業種）/ version（ロジックバージョン）/ account（送信アドレス）/
        day・week・month（期間。設定のタイムゾーンでの日付）
試験モードの記録は既定で含めない。
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from salesai import settings
from salesai.clock import iso, parse_iso
from salesai.leads import CATEGORIES as DEFAULT_CATEGORIES

DIMENSIONS = ("category", "industry", "version", "account", "day", "week", "month")
METRICS = ("sent", "replies", "unsubscribes", "bounces", "auto", "errors")
_KIND_TO_METRIC = {
    "reply": "replies",
    "unsubscribe": "unsubscribes",
    "bounce": "bounces",
    "auto": "auto",
}


def _empty() -> dict[str, float]:
    return {m: 0 for m in METRICS}


def _finish(row: dict[str, float]) -> dict[str, float]:
    sent = row["sent"]
    row["reply_rate"] = round(row["replies"] / sent, 4) if sent else 0.0
    row["unsubscribe_rate"] = round(row["unsubscribes"] / sent, 4) if sent else 0.0
    return row


def _period_key(d: date, dim: str) -> str:
    if dim == "day":
        return d.isoformat()
    if dim == "week":
        monday = d - timedelta(days=d.weekday())
        return f"{monday.isoformat()}週"
    return f"{d.year:04d}-{d.month:02d}"


def build(
    conn: sqlite3.Connection,
    *,
    by: tuple[str, ...] = DIMENSIONS,
    since: datetime | None = None,
    until: datetime | None = None,
    account: str | None = None,
    include_dry_run: bool = False,
    labels: dict[str, str] | None = None,
) -> dict[str, Any]:
    """集計する。labels はプロファイルの区分の表示名（strategy.categories）。"""
    labels = labels or DEFAULT_CATEGORIES
    tz = ZoneInfo(settings.get(conn, "timezone"))
    where = ["s.result IN ('sent', 'failed')"]
    params: list[Any] = []
    if not include_dry_run:
        where.append("s.dry_run = 0")
    if since is not None:
        where.append("s.sent_at >= ?")
        params.append(iso(since))
    if until is not None:
        where.append("s.sent_at < ?")
        params.append(iso(until))
    if account:
        where.append("a.address = ?")
        params.append(account.lower())
    rows = conn.execute(
        "SELECT s.id, s.result, s.sent_at, s.strategy_version, l.industry, l.category, a.address"
        " FROM sends s JOIN drafts d ON d.id = s.draft_id JOIN leads l ON l.id = d.lead_id"
        " LEFT JOIN accounts a ON a.id = s.account_id WHERE " + " AND ".join(where),
        params,
    ).fetchall()
    kinds: dict[int, set[str]] = defaultdict(set)
    if rows:
        for r in conn.execute("SELECT send_id, kind FROM replies WHERE send_id IS NOT NULL"):
            kinds[int(r["send_id"])].add(str(r["kind"]))

    total = _empty()
    groups: dict[str, dict[str, dict[str, float]]] = {d: defaultdict(_empty) for d in by}
    for r in rows:
        metrics = _empty()
        if r["result"] == "sent":
            metrics["sent"] = 1
        else:
            metrics["errors"] = 1
        for k in kinds.get(int(r["id"]), ()):
            metrics[_KIND_TO_METRIC[k]] = 1
        local = parse_iso(r["sent_at"]).astimezone(tz).date()
        keys = {
            "category": labels.get(r["category"], r["category"]),
            "industry": r["industry"] or "（未設定）",
            "version": f"v{r['strategy_version']}",
            "account": r["address"] or "（不明）",
            "day": _period_key(local, "day"),
            "week": _period_key(local, "week"),
            "month": _period_key(local, "month"),
        }
        for m, v in metrics.items():
            total[m] += v
            for dim in by:
                groups[dim][keys[dim]][m] += v
    return {
        "funnel": funnel(conn, include_dry_run=include_dry_run, labels=labels),
        "filters": {
            "since": iso(since) if since else None,
            "until": iso(until) if until else None,
            "account": account,
            "include_dry_run": include_dry_run,
        },
        "total": _finish(total),
        "by": {
            dim: [{"key": k, **_finish(v)} for k, v in sorted(groups[dim].items())] for dim in by
        },
    }


def summary_text(data: dict[str, Any]) -> str:
    """人に渡す・コピーするための短い要約。"""
    t = data["total"]
    f = data.get("funnel")
    lines = []
    if f:
        lines.append(
            f"収集 {f['leads']} 件（Instagram 候補 {f['instagram_candidates']} 件）"
            f" / クライアント評価 {f['evaluated']} 件のうち営業したい {f['want']} 件"
            f"（{f['want_rate']:.0%}） / 商談 {f['meetings']} 件 / 成約 {f['won']} 件"
        )
    lines += [
        f"送信 {int(t['sent'])} 通 / 返信 {int(t['replies'])} 件（返信率 {t['reply_rate']:.1%}）"
        f" / 停止 {int(t['unsubscribes'])} 件 / 不達 {int(t['bounces'])} 件"
        f" / エラー {int(t['errors'])} 件"
    ]
    for dim, label in (
        ("category", "ターゲット区分別"),
        ("version", "ロジックバージョン別"),
        ("industry", "業種別"),
        ("account", "アドレス別"),
    ):
        rows = data["by"].get(dim) or []
        if rows:
            parts = [
                f"{r['key']}: 送信{int(r['sent'])} 返信{int(r['replies'])}（{r['reply_rate']:.1%}）"
                for r in rows
            ]
            lines.append(f"{label}: " + "、".join(parts))
    return "\n".join(lines)


def _rate(a: float, b: float) -> float:
    return round(a / b, 4) if b else 0.0


def funnel(
    conn: sqlite3.Connection,
    include_dry_run: bool = False,
    labels: dict[str, str] | None = None,
) -> dict[str, Any]:
    """収集から成約までの数（営業分析）。区分は DB にあるものを、labels の表示名で出す。"""
    labels = labels or DEFAULT_CATEGORIES
    dry = "" if include_dry_run else " AND s.dry_run = 0"

    def one(sql: str) -> int:
        return int(conn.execute(sql).fetchone()[0])

    leads_total = one("SELECT COUNT(*) FROM leads")
    instagram = one(
        "SELECT COUNT(*) FROM leads WHERE source = 'instagram' OR similarity_score IS NOT NULL"
    )
    evaluated = one("SELECT COUNT(*) FROM leads WHERE client_eval IS NOT NULL")
    want = one("SELECT COUNT(*) FROM leads WHERE client_eval = 'want'")
    conditional = one("SELECT COUNT(*) FROM leads WHERE client_eval = 'conditional'")
    mail_sent = one(
        "SELECT COUNT(*) FROM sends s WHERE s.result = 'sent' AND s.channel = 'email'" + dry
    )
    form_sent = one(
        "SELECT COUNT(*) FROM sends s WHERE s.result = 'sent' AND s.channel = 'form'" + dry
    )
    replied = one(
        "SELECT COUNT(DISTINCT r.send_id) FROM replies r JOIN sends s ON s.id = r.send_id"
        " WHERE r.kind IN ('reply', 'unsubscribe')" + dry
    )
    meetings = one(
        "SELECT COUNT(*) FROM leads WHERE deal_status IN ('meeting_set', 'proposal', 'won', 'lost')"
    )
    won = one("SELECT COUNT(*) FROM leads WHERE deal_status = 'won'")
    sent = mail_sent + form_sent
    by_category = []
    present = [r[0] for r in conn.execute("SELECT DISTINCT category FROM leads")]
    order = [k for k in labels if k in present] + sorted(k for k in present if k not in labels)
    for key in order:
        label = labels.get(key, key)
        row = conn.execute(
            "SELECT COUNT(*), AVG(fit_score), SUM(client_eval = 'want'),"
            " SUM(client_eval IS NOT NULL), SUM(deal_status IN ('meeting_set', 'proposal', 'won',"
            " 'lost')), SUM(deal_status = 'won') FROM leads WHERE category = ?",
            (key,),
        ).fetchone()
        if row[0]:
            by_category.append(
                {
                    "key": label,
                    "leads": row[0],
                    "avg_fit_score": round(row[1], 1) if row[1] is not None else None,
                    "want_rate": _rate(row[2] or 0, row[3] or 0),
                    "meetings": row[4] or 0,
                    "won": row[5] or 0,
                }
            )
    return {
        "leads": leads_total,
        "instagram_candidates": instagram,
        "evaluated": evaluated,
        "want": want,
        "conditional": conditional,
        #: クライアントが「営業したい」と判断した割合（仕様書 13-3 の評価項目）
        "want_rate": _rate(want, evaluated),
        "mail_sent": mail_sent,
        "form_sent": form_sent,
        "replies": replied,
        "reply_rate": _rate(replied, sent),
        "meetings": meetings,
        "meeting_rate": _rate(meetings, sent),
        "won": won,
        "by_category": by_category,
    }
