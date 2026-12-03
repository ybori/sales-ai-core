"""リスト集めを小分けにして頼む・まとまりごとに品質を点検する（2026-12-03）。

一度に多くの件数を頼むと、AI はサイトを1社ずつ読まずに、まとめて機械的に登録しがちになる
（50件を頼んだ試験で、全社が同じ点数・同じ理由・題名を写しただけのメモになった）。
そこで営業AI が、1回の依頼を CHUNK 件までにして何回かに分けて頼み、
回ごとに登録したリードを点検する。
手抜きの印が見つかったら、続きを頼まずに止めて、画面で知らせる。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

#: 1回の依頼で登録させる件数（送れる数に数える相手）
CHUNK = 10
#: 1つの作業で頼む回数の上限
MAX_ROUNDS = 20
#: 小分けにする作業
CHUNKED = ("collect", "night")
#: これより少ないまとまりは点検しない（たまたま同じになることがあるため）
QUALITY_MIN = 5


def clause(count: int) -> str:
    """依頼文に添える、この回の件数と集め方の決まり。"""
    return (
        f"この回の依頼でリストに登録するのは、送れる数に数える相手（lead add の結果の counted が"
        f" true）を {count} 件までにしてください。{count} 件に届いたら集めるのをやめ、"
        "残りの手順に進んでください。続きが要るときは、営業AI がもう一度頼みます。"
        "1社ずつ lead precheck で下調べし、見つかったページを読んで、その会社で確かめたことだけで"
        "採点・調査メモ・事業内容を書いてください。コマンドをまとめて回して機械的に登録しないで"
        "ください（下調べしていない相手、ほかの会社と同じ文、ページの題名を写しただけのメモは"
        "登録できません）。"
    )


def counted_added(conn: sqlite3.Connection, start: str, end: str) -> int:
    """start より後、end までに登録した、送れる数に数えるリードの数。"""
    from salesai.leads import MIN_SEND_SCORE

    row = conn.execute(
        "SELECT COUNT(*) FROM leads WHERE created_at > ? AND created_at <= ?"
        " AND eligibility = 'ok' AND (fit_score IS NULL OR fit_score >= ?)",
        (start, end, MIN_SEND_SCORE),
    ).fetchone()
    return int(row[0] or 0)


def remaining(conn: sqlite3.Connection, strategy_dir: Path, now: datetime) -> int:
    """今日まだ集める件数（送れる枠に足りない数。今日調べる上限に達していれば 0）。"""
    from salesai import leads, progress, settings, strategy

    need, _ = progress.goal_for(conn, "collect", now)
    local = now.astimezone(ZoneInfo(settings.get(conn, "timezone")))
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    added = sum(leads.added_since(conn, start).values())
    room = strategy.load_daily_target(strategy_dir).max_candidates - added
    return need if room > 0 else 0


def _same_share(values: list[str]) -> float:
    """いちばん多い値が、全体のどれだけを占めるか（空の値は数えない）。"""
    found = [v for v in values if v]
    if not found:
        return 0.0
    top = max(found.count(v) for v in set(found))
    return top / len(values)


def quality(
    conn: sqlite3.Connection, start: str, end: str, priorities: tuple[str, ...]
) -> tuple[list[str], bool]:
    """まとまり（start〜end に登録した送信対象）の手抜きの印。（知らせること, 止めるか）。"""
    from salesai import leads

    rows = conn.execute(
        "SELECT fit_score, fit_reason, business, priority_checks FROM leads"
        " WHERE created_at > ? AND created_at <= ? AND eligibility = 'ok'",
        (start, end),
    ).fetchall()
    n = len(rows)
    if n < QUALITY_MIN:
        return [], False
    problems: list[str] = []
    stop = False
    scores = [r["fit_score"] for r in rows if r["fit_score"] is not None]
    if len(scores) >= QUALITY_MIN and len(set(scores)) == 1:
        problems.append(f"{n} 社の点数が、すべて {scores[0]} 点でした（採点で差を付けていません）")
        stop = True
    reasons = [
        json.dumps(sorted(leads._reason_texts(str(r["fit_reason"] or ""))), ensure_ascii=False)
        for r in rows
    ]
    if _same_share([v if v != "[]" else "" for v in reasons]) >= 0.5:
        problems.append(f"{n} 社の半分以上で、採点の理由が同じ文でした")
        stop = True
    business = [leads._flat_text(str(r["business"] or "")) for r in rows]
    if _same_share(business) >= 0.5:
        problems.append(f"{n} 社の半分以上で、事業内容が同じ文でした")
        stop = True
    if priorities and all(
        all(c.get("met") is None for c in leads.priority_list(r["priority_checks"])) for r in rows
    ):
        problems.append(f"{n} 社のどれでも、優先条件を確かめていません（すべて未確認でした）")
    return problems, stop
