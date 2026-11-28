"""レポートの集計（イシュー #23）。T-19：固定データに対して手計算と一致する。"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from salesai import report

# 固定データ（JST）:
#   send  業種    ver  アドレス  日時(JST)          結果    返信
#   1     製造業  1    a        2026-11-30(月) 10時 sent    reply
#   2     製造業  1    a        2026-11-30(月) 11時 sent    unsubscribe
#   3     製造業  2    b        2026-12-01(火) 10時 sent    -
#   4     小売業  2    b        2026-12-01(火) 11時 sent    bounce
#   5     小売業  2    a        2026-12-07(月) 10時 failed  -
#   6     小売業  2    a        2026-12-07(月) 11時 sent    reply + auto
#   7     製造業  1    a        2026-11-30(月) 12時 sent（試験モード）reply
#   8     製造業  1    a        2026-11-30(月) 13時 skipped
SENDS = [
    (1, "製造業", 1, 1, "2026-11-30T01:00:00+00:00", "sent", 0, ["reply"]),
    (2, "製造業", 1, 1, "2026-11-30T02:00:00+00:00", "sent", 0, ["unsubscribe"]),
    (3, "製造業", 2, 2, "2026-12-01T01:00:00+00:00", "sent", 0, []),
    (4, "小売業", 2, 2, "2026-12-01T02:00:00+00:00", "sent", 0, ["bounce"]),
    (5, "小売業", 2, 1, "2026-12-07T01:00:00+00:00", "failed", 0, []),
    (6, "小売業", 2, 1, "2026-12-07T02:00:00+00:00", "sent", 0, ["reply", "auto"]),
    (7, "製造業", 1, 1, "2026-11-30T03:00:00+00:00", "sent", 1, ["reply"]),
    (8, "製造業", 1, 1, "2026-11-30T04:00:00+00:00", "skipped", 0, []),
]


def load(conn: sqlite3.Connection) -> None:
    for i, addr in ((1, "a@s.example"), (2, "b@s.example")):
        conn.execute(
            "INSERT INTO accounts(id, address, kind, host, port, daily_cap, created_at)"
            " VALUES (?, ?, 'smtp', 'h', 25, 50, 't')",
            (i, addr),
        )
    for n, industry, ver, acc, at, result, dry, kinds in SENDS:
        conn.execute(
            "INSERT INTO leads(id, company, domain, url, source_url, industry, eligibility,"
            " created_at, updated_at) VALUES (?, ?, ?, 'u', 's', ?, 'ok', 't', 't')",
            (n, f"c{n}", f"c{n}.jp", industry),
        )
        conn.execute(
            "INSERT INTO drafts(id, lead_id, channel, subject_ai, subject, body_ai, body_final,"
            " status, strategy_version, created_at, updated_at)"
            " VALUES (?, ?, 'email', 's', 's', 'b', 'b', 'sent', ?, 't', 't')",
            (n, n, ver),
        )
        conn.execute(
            "INSERT INTO sends(id, draft_id, account_id, channel, result, strategy_version,"
            " dry_run, sent_at) VALUES (?, ?, ?, 'email', ?, ?, ?, ?)",
            (n, n, acc, result, ver, dry, at),
        )
        for j, k in enumerate(kinds):
            conn.execute(
                "INSERT INTO replies(send_id, account_id, imap_uid, kind, received_at)"
                " VALUES (?, ?, ?, ?, 't')",
                (n, acc, f"{n}-{j}", k),
            )


def by(data: dict, dim: str) -> dict[str, dict]:  # type: ignore[type-arg]
    return {r["key"]: r for r in data["by"][dim]}


def test_t19_totals(conn: sqlite3.Connection) -> None:
    load(conn)
    t = report.build(conn)["total"]
    assert (t["sent"], t["errors"], t["replies"], t["unsubscribes"], t["bounces"], t["auto"]) == (
        5,
        1,
        2,
        1,
        1,
        1,
    )
    assert t["reply_rate"] == 0.4 and t["unsubscribe_rate"] == 0.2


def test_t19_dimensions(conn: sqlite3.Connection) -> None:
    load(conn)
    data = report.build(conn)
    ind = by(data, "industry")
    assert (ind["製造業"]["sent"], ind["製造業"]["replies"], ind["製造業"]["unsubscribes"]) == (
        3,
        1,
        1,
    )
    assert (ind["小売業"]["sent"], ind["小売業"]["errors"], ind["小売業"]["bounces"]) == (2, 1, 1)
    ver = by(data, "version")
    assert (ver["v1"]["sent"], ver["v1"]["replies"], ver["v1"]["reply_rate"]) == (2, 1, 0.5)
    assert (ver["v2"]["sent"], ver["v2"]["replies"], ver["v2"]["errors"]) == (3, 1, 1)
    acc = by(data, "account")
    assert (acc["a@s.example"]["sent"], acc["a@s.example"]["errors"]) == (3, 1)
    assert acc["b@s.example"]["sent"] == 2
    day = by(data, "day")
    assert [k for k in day] == ["2026-11-30", "2026-12-01", "2026-12-07"]
    assert day["2026-12-07"]["sent"] == 1 and day["2026-12-07"]["errors"] == 1
    week = by(data, "week")
    assert week["2026-11-30週"]["sent"] == 4 and week["2026-12-07週"]["sent"] == 1
    month = by(data, "month")
    assert month["2026-11"]["sent"] == 2 and month["2026-12"]["sent"] == 3


def test_filters(conn: sqlite3.Connection) -> None:
    load(conn)
    jst_dec1 = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)  # 12/1 0:00 JST
    t = report.build(conn, since=jst_dec1)["total"]
    assert t["sent"] == 3
    t = report.build(conn, until=jst_dec1)["total"]
    assert t["sent"] == 2
    t = report.build(conn, account="B@s.example")["total"]
    assert t["sent"] == 2
    t = report.build(conn, include_dry_run=True)["total"]
    assert t["sent"] == 6 and t["replies"] == 3
    only = report.build(conn, by=("version",))
    assert set(only["by"]) == {"version"}


def test_empty_and_summary(conn: sqlite3.Connection) -> None:
    data = report.build(conn)
    assert data["total"]["sent"] == 0 and data["total"]["reply_rate"] == 0.0
    load(conn)
    text = report.summary_text(report.build(conn))
    assert "送信 5 通" in text and "返信率 40.0%" in text and "v1" in text
