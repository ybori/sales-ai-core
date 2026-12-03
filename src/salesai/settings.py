"""設定（settings テーブル）。

上限・間隔はコード上の最大値（rules.py）を超える値を保存できない（R-04、T-03）。
変更は監査ログに残す。
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import time

from salesai import rules
from salesai.db import audit
from salesai.errors import ValidationError

DEFAULTS: dict[str, str] = {
    "sender_name": "",
    "sender_company": "",
    "sender_address": "",
    "sender_contact": "",
    #: 署名の「その他」（営業時間など。署名のいちばん下）
    "sender_signature": "",
    #: 部署・役職（署名で名前の前に入る）とウェブサイト
    "sender_title": "",
    "sender_url": "",
    #: 署名を囲む線の形（rules.LINE_STYLES）と、「自分で入れる」ときの1行
    "signature_line": "thin",
    "signature_line_custom": "",
    "link_tracking": "1",
    "auto_update": "1",
    "tracked_domains": "",
    "sender_phone": "",
    "daily_cap_forms": str(rules.HARD_MAX_FORMS_PER_DAY),
    "daily_cap_total": "100",
    "min_interval_seconds": "120",
    "window_start": "09:00",
    "window_end": "18:00",
    "window_days": "0,1,2,3,4",
    "timezone": "Asia/Tokyo",
    "test_mode": "0",
    "strategy_version": "0",
    #: 自動送信モード（管理画面のスイッチだけで切り替える）。オンなら、自動チェックを通った
    #: 下書きをスクリプトが承認し、定期実行が送信まで行う。固定ルールはそのまま効く
    "auto_send": "0",
    #: 定期実行のオン・オフ（管理画面のスイッチ）。オフなら routine は何もせずに終わる
    "routine_enabled": "1",
    #: AI ツールの定期実行機能に登録した内容（例「毎日 9:00 に毎日の営業作業」）。空なら未登録
    "routine_schedule": "",
    "routine_registered_at": "",
    #: 使う AI ツール（claude / codex）。空なら未接続（FR-15）
    "ai_tool": "",
    #: もう片方の AI ツールも併用する（1）。使っている方の利用枠が上限に達したら、もう片方が続ける
    "ai_backup": "0",
    #: アプリの定期実行の時刻（FR-17）。夜はリスト集めと文面作り、朝は自動送信モードのときの送信
    "schedule_night": "02:00",
    "schedule_morning": "09:30",
    #: はじめの準備（onboarding.py）：あとでにした手順・メールの文面を決めた・毎晩の準備を決めた
    "onboard_skipped": "",
    "onboard_mail": "",
    "onboard_nightly": "",
}

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def get(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return DEFAULTS.get(key, "")
    return str(row["value"])


def get_all(conn: sqlite3.Connection) -> dict[str, str]:
    out = dict(DEFAULTS)
    for row in conn.execute("SELECT key, value FROM settings"):
        out[row["key"]] = row["value"]
    return out


def validate(key: str, value: str) -> str:
    """値を検証して正規化した文字列を返す。不正なら ValidationError。"""
    value = value.strip()
    if key not in DEFAULTS:
        raise ValidationError("unknown_setting", f"設定項目 {key} はありません")
    if key == "daily_cap_total":
        n = _int(key, value)
        if not 0 <= n <= rules.HARD_MAX_TOTAL:
            raise ValidationError(
                "cap_exceeds_max",
                f"全体の1日上限は 0〜{rules.HARD_MAX_TOTAL} 通の範囲で設定してください",
                hint="上限はコード上の最大値を超えられません（固定ルール R-04）",
            )
        return str(n)
    if key == "daily_cap_forms":
        n = _int(key, value)
        if not 0 <= n <= rules.HARD_MAX_FORMS_PER_DAY:
            raise ValidationError(
                "cap_exceeds_max",
                f"フォーム送信の1日上限は 0〜{rules.HARD_MAX_FORMS_PER_DAY} 件の"
                "範囲で設定してください",
                hint="上限はコード上の最大値を超えられません（固定ルール R-04）",
            )
        return str(n)
    if key == "min_interval_seconds":
        n = _int(key, value)
        if n < rules.HARD_MIN_INTERVAL_SECONDS:
            raise ValidationError(
                "interval_below_min",
                f"送信間隔は {rules.HARD_MIN_INTERVAL_SECONDS} 秒以上にしてください",
                hint="間隔の下限はコード上で決まっています（固定ルール R-08）",
            )
        return str(n)
    if key in ("window_start", "window_end", "schedule_night", "schedule_morning"):
        if not _TIME_RE.match(value):
            raise ValidationError("invalid_time", "時刻は HH:MM の形式で入力してください")
        return value
    if key == "window_days":
        try:
            days = sorted({int(d) for d in value.split(",") if d.strip()})
        except ValueError as e:
            raise ValidationError("invalid_days", "曜日は 0（月）〜6（日）をカンマ区切りで") from e
        if not days or any(d < 0 or d > 6 for d in days):
            raise ValidationError("invalid_days", "曜日は 0（月）〜6（日）をカンマ区切りで")
        return ",".join(str(d) for d in days)
    if key == "auto_send":
        if value not in ("0", "1"):
            raise ValidationError("invalid_bool", "auto_send は 0 か 1 です")
        return value
    if key == "routine_enabled":
        if value not in ("0", "1"):
            raise ValidationError("invalid_bool", "routine_enabled は 0 か 1 です")
        return value
    if key == "ai_backup":
        if value not in ("0", "1"):
            raise ValidationError("invalid_bool", "ai_backup は 0 か 1 です")
        return value
    if key == "ai_tool":
        if value not in ("", "claude", "codex"):
            raise ValidationError("invalid_ai_tool", "AI ツールは claude か codex です")
        return value
    if key == "auto_update":
        if value not in ("0", "1"):
            raise ValidationError("invalid_bool", "auto_update は 0 か 1 です")
        return value
    if key == "link_tracking":
        if value not in ("0", "1"):
            raise ValidationError("invalid_bool", "link_tracking は 0 か 1 です")
        return value
    if key == "tracked_domains":
        from salesai import linktag

        try:
            return ", ".join(linktag.parse_domains(value))
        except ValueError as e:
            raise ValidationError("invalid_domains", str(e)) from e
    if key == "test_mode":
        if value not in ("0", "1"):
            raise ValidationError("invalid_bool", "test_mode は 0 か 1 です")
        return value
    if key == "strategy_version":
        return str(_int(key, value))
    if key == "timezone":
        from zoneinfo import ZoneInfo

        try:
            ZoneInfo(value)
        except Exception as e:
            raise ValidationError("invalid_timezone", f"タイムゾーン {value} は使えません") from e
        return value
    if key == "sender_address" and value and (problem := rules.address_problem(value)):
        raise ValidationError("invalid_sender", problem, hint="メールの末尾に必ず表示されます")
    if key == "sender_signature":
        value = "\n".join(ln.rstrip() for ln in value.replace("\r\n", "\n").split("\n")).strip()
        if sig_problem := rules.signature_problem(value):
            raise ValidationError("invalid_signature", sig_problem)
        return value
    if key == "sender_title":
        value = value.strip()
        if title_problem := rules.one_line_problem(value, "部署・役職", rules.TITLE_MAX):
            raise ValidationError("invalid_signature", title_problem)
        return value
    if key == "sender_url":
        value = value.strip()
        if url_problem := rules.url_problem(value):
            raise ValidationError("invalid_signature", url_problem)
        return value
    if key == "signature_line":
        if value not in rules.LINE_STYLES:
            raise ValidationError("invalid_signature", "線の形を選んでください")
        return value
    if key == "signature_line_custom":
        value = value.strip()
        if line_problem := rules.line_custom_problem(value):
            raise ValidationError("invalid_signature", line_problem)
        return value
    if key == "sender_contact" and value and (problem := rules.contact_problem(value)):
        raise ValidationError("invalid_sender", problem, hint="メールの末尾に必ず表示されます")
    if len(value) > 500:
        raise ValidationError("too_long", f"{key} は500文字以内にしてください")
    return value


def set_value(conn: sqlite3.Connection, key: str, value: str, actor: str = "user") -> None:
    normalized = validate(key, value)
    before = get(conn, key)
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, normalized),
    )
    if before != normalized:
        audit(conn, actor, "setting.change", key, f"{before!r} -> {normalized!r}")


def _int(key: str, value: str) -> int:
    try:
        return int(value)
    except ValueError as e:
        raise ValidationError("invalid_number", f"{key} は整数で入力してください") from e


# ---- 型付きの読み出し -----------------------------------------------------------------


@dataclass(frozen=True)
class SendSettings:
    sender: rules.SenderInfo
    window: rules.SendWindow
    total_daily_cap: int
    min_interval_seconds: int
    test_mode: bool
    timezone: str


def _parse_time(value: str, fallback: str) -> time:
    v = value if _TIME_RE.match(value) else fallback
    h, m = v.split(":")
    return time(int(h), int(m))


def load_send_settings(conn: sqlite3.Connection) -> SendSettings:
    s = get_all(conn)
    tz = s["timezone"]
    try:
        days = frozenset(int(d) for d in s["window_days"].split(",") if d.strip())
    except ValueError:
        days = frozenset()
    return SendSettings(
        sender=rules.SenderInfo(
            name=s["sender_name"],
            company=s["sender_company"],
            address=s["sender_address"],
            contact=s["sender_contact"],
            signature=s["sender_signature"],
            title=s["sender_title"],
            url=s["sender_url"],
            line=s["signature_line"],
            line_custom=s["signature_line_custom"],
        ),
        window=rules.SendWindow(
            start=_parse_time(s["window_start"], DEFAULTS["window_start"]),
            end=_parse_time(s["window_end"], DEFAULTS["window_end"]),
            days=days,
            tz=tz,
        ),
        # DB を直接書き換えられても、実効値は rules 側で最大値に丸められる
        total_daily_cap=int(s["daily_cap_total"] or 0),
        min_interval_seconds=int(s["min_interval_seconds"] or 0),
        test_mode=s["test_mode"] == "1",
        timezone=tz,
    )


def setup_complete(conn: sqlite3.Connection) -> bool:
    """初回セットアップが済んでいるか（送信者情報と有効な送信アドレスがある）。"""
    s = load_send_settings(conn)
    has_account = conn.execute("SELECT 1 FROM accounts WHERE enabled = 1 LIMIT 1").fetchone()
    return s.sender.is_complete() and has_account is not None
