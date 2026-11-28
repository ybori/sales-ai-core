"""問い合わせフォームの項目対応表（イシュー #32）。

AI がフォームを読んで作った対応表を検証して保存する。送信はスクリプト（formfill.py）が
この対応表どおりに行う。AI が送信そのものを行うことはない。

対応表の形:
{
  "lead_id": 3,
  "form_url": "https://example.jp/contact/",
  "fields": [
    {"selector": "#name", "value": "sender_name"},
    {"selector": "#kind", "select": "その他"},
    {"selector": "#agree", "check": true},
    {"selector": "#message", "value": "body"}
  ],
  "submit": "#submit",
  "confirm": "#send",          … 確認画面の「送信」ボタン（なければ省く）
  "success_text": "送信完了",   … 完了画面に出る文言（なければ省く）
  "char_limit": 1000,          … 本文の文字数の上限（分かる場合）
  "captcha": false             … CAPTCHA があれば true（送らない）
}
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any

from salesai.clock import iso, system_clock
from salesai.db import audit
from salesai.errors import NotFoundError, ValidationError

#: 入力欄に入れられる値（送信者情報と、下書きの件名・本文）
VALUE_KEYS = (
    "sender_name",
    "sender_company",
    "sender_email",
    "sender_phone",
    "sender_address",
    "sender_contact",
    "subject",
    "body",
)
_MAP_KEYS = {
    "lead_id",
    "form_url",
    "fields",
    "submit",
    "confirm",
    "success_text",
    "char_limit",
    "captcha",
}
_FIELD_KEYS = {"selector", "value", "select", "check", "fixed"}


def _selector_ok(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value.strip()) <= 300


def validate(obj: Any) -> dict[str, Any]:
    """対応表を検証し、保存する形にして返す。不正なら直し方を返す。"""
    if not isinstance(obj, dict):
        raise ValidationError("invalid_json", "対応表は JSON オブジェクトで渡してください")
    errors: list[str] = []
    unknown = set(obj) - _MAP_KEYS
    if unknown:
        errors.append(
            f"知らない項目があります: {sorted(unknown)}（使える項目: {sorted(_MAP_KEYS)}）"
        )
    if obj.get("lead_id") is None:
        errors.append("lead_id は必須です")
    url = str(obj.get("form_url") or "")
    if not url.startswith(("http://", "https://")):
        errors.append("form_url は http(s):// で始まる URL にしてください")
    if not _selector_ok(obj.get("submit")):
        errors.append("submit（送信ボタンのセレクタ）は必須です")
    if "confirm" in obj and obj["confirm"] is not None and not _selector_ok(obj["confirm"]):
        errors.append("confirm は確認画面の送信ボタンのセレクタにしてください")
    limit = obj.get("char_limit")
    if limit is not None and (not isinstance(limit, int) or limit <= 0):
        errors.append("char_limit は 1 以上の整数にしてください")
    fields = obj.get("fields")
    body_fields = 0
    if not isinstance(fields, list) or not fields:
        errors.append("fields に入力欄を1つ以上書いてください")
        fields = []
    for i, f in enumerate(fields):
        if not isinstance(f, dict):
            errors.append(f"fields[{i}] はオブジェクトにしてください")
            continue
        if set(f) - _FIELD_KEYS:
            errors.append(f"fields[{i}] に知らない項目があります: {sorted(set(f) - _FIELD_KEYS)}")
        if not _selector_ok(f.get("selector")):
            errors.append(f"fields[{i}].selector は必須です")
        kinds = [k for k in ("value", "select", "check", "fixed") if k in f]
        if len(kinds) != 1:
            errors.append(
                f"fields[{i}] には value / select / check / fixed のどれか1つを書いてください"
            )
            continue
        kind = kinds[0]
        if kind == "value":
            if f["value"] not in VALUE_KEYS:
                errors.append(f"fields[{i}].value は {list(VALUE_KEYS)} のどれかです")
            elif f["value"] == "body":
                body_fields += 1
        elif kind == "select" and not (isinstance(f["select"], str) and f["select"].strip()):
            errors.append(f"fields[{i}].select には選ぶ選択肢の文字を書いてください")
        elif kind == "check" and f["check"] is not True:
            errors.append(f"fields[{i}].check は true だけです（同意欄などにチェックを入れる）")
        elif kind == "fixed" and not isinstance(f["fixed"], str):
            errors.append(f"fields[{i}].fixed は文字列にしてください")
    if fields and body_fields != 1:
        errors.append('本文の入力欄（"value": "body"）をちょうど1つ書いてください')
    if errors:
        raise ValidationError(
            "invalid_form_map",
            "フォームの対応表が不正です",
            hint=" / ".join(errors),
            details=errors,
        )
    return {
        "lead_id": int(obj["lead_id"]),
        "form_url": url,
        "fields": fields,
        "submit": obj["submit"].strip(),
        "confirm": (obj.get("confirm") or "").strip() or None,
        "success_text": str(obj.get("success_text") or "").strip() or None,
        "char_limit": limit,
        "captcha": bool(obj.get("captcha", False)),
    }


def put(
    conn: sqlite3.Connection, obj: Any, now: datetime | None = None, actor: str = "ai"
) -> dict[str, Any]:
    """対応表を保存する。フォームの URL はリードのフォーム URL と同じでなければならない。"""
    m = validate(obj)
    lead = conn.execute("SELECT * FROM leads WHERE id = ?", (m["lead_id"],)).fetchone()
    if lead is None:
        raise NotFoundError("lead_not_found", f"リード id={m['lead_id']} はありません")
    if lead["form_url"] and lead["form_url"].rstrip("/") != m["form_url"].rstrip("/"):
        raise ValidationError(
            "form_url_mismatch",
            "対応表の form_url が、リードに登録したフォームの URL と違います",
            hint=f"リードのフォーム: {lead['form_url']}",
        )
    if not lead["form_url"]:
        raise ValidationError(
            "no_form_url",
            "このリードにはフォームの URL がありません",
            hint="先に salesai lead update で form_url を登録してください",
        )
    stamp = iso(now or system_clock())
    conn.execute(
        "INSERT INTO form_maps(lead_id, fields_json, char_limit, checked_at) VALUES (?, ?, ?, ?)"
        " ON CONFLICT(lead_id) DO UPDATE SET fields_json = excluded.fields_json,"
        " char_limit = excluded.char_limit, checked_at = excluded.checked_at",
        (m["lead_id"], json.dumps(m, ensure_ascii=False), m["char_limit"], stamp),
    )
    if m["captcha"] and lead["eligibility"] == "ok" and not lead["email"]:
        conn.execute(
            "UPDATE leads SET eligibility = 'captcha', eligibility_evidence = ? WHERE id = ?",
            ("問い合わせフォームに CAPTCHA があります", m["lead_id"]),
        )
    audit(conn, actor, "form.map_put", str(m["lead_id"]), now=now)
    return m


def get(conn: sqlite3.Connection, lead_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT fields_json, char_limit FROM form_maps WHERE lead_id = ?", (lead_id,)
    ).fetchone()
    if row is None:
        return None
    data: dict[str, Any] = json.loads(row["fields_json"])
    # 文字数の上限は列の値を正とする（下書きの検査と送信時の判定で同じ値を使う）
    data["char_limit"] = row["char_limit"]
    return data
