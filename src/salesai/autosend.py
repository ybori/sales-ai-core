"""自動送信モード：AI の下書きを、自動チェックを通ったときだけスクリプトが承認する。

自動送信モードは、人が管理画面のスイッチでだけ切り替える（AI からは切り替えない）。
オンのとき、下書きを保存するたびに `check` で次のことを確かめ、通れば `drafts.approve(actor="auto")`
で承認する。通らなければ承認待ちに残し、理由を下書きの auto_check に書く（人が管理画面で見て直す）。

- 書きかけの印（「確認中」「〇〇」「{{」など）が残っていない
- 相手（会社名・屋号・代表者の姓）に触れている（別の相手の文面の取り違えを防ぐ）
- 実績や成果の数字は、営業ロジックの「使える実績」か、相手の調査結果に書かれた数字だけ

承認したあとも、送信の可否は固定ルール（R-01〜R-09）が今までどおり判定する。
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

from salesai import drafts, leads, mailguide
from salesai import settings as settings_mod

#: 書きかけ・差し替え前の印
PLACEHOLDERS = (
    "確認中",
    "要確認",
    "未確認",
    "〇〇",
    "○○",
    "××",
    "XX",
    "{{",
    "}}",
    "（ここに",
    "(ここに",
    "TODO",
    "TBD",
    "差し替え",
)
#: 実績や成果の主張になりやすい数字（例「15%」「1.4倍」「100社」「3,000件」「500万円」）
_CLAIM_RE = re.compile(r"(\d[\d,，．.]*)\s*(?:%|％|倍|社|件|名|人|店舗|校|万|億|円|ヶ月|か月|年)")
_LEGAL_RE = re.compile(
    r"(株式会社|有限会社|合同会社|一般社団法人|一般財団法人|医療法人|\(株\)|（株）)"
)
_SPLIT_RE = re.compile(r"[\s　・/／()（）「」『』,、]+")


def enabled(conn: sqlite3.Connection) -> bool:
    return settings_mod.get(conn, "auto_send") == "1"


def set_enabled(conn: sqlite3.Connection, on: bool, actor: str = "user") -> None:
    """管理画面のスイッチから呼ぶ。AI からは呼ばない。"""
    settings_mod.set_value(conn, "auto_send", "1" if on else "0", actor=actor)


def _section(text: str, heading: str) -> str:
    m = re.search(rf"^##\s+{re.escape(heading)}\s*$(.*?)(?=^##\s|\Z)", text, re.M | re.S)
    return m.group(1) if m else ""


def _numbers(text: str) -> set[str]:
    return {re.sub(r"[,，]", "", n).replace("．", ".") for n in re.findall(r"\d[\d,，．.]*", text)}


def recipient_tokens(lead: dict[str, Any]) -> list[str]:
    """文面に入っているはずの、相手を指す語（会社名・屋号・代表者の姓）。"""
    tokens: list[str] = []
    company = _LEGAL_RE.sub(" ", str(lead.get("company") or ""))
    tokens += [t for t in _SPLIT_RE.split(company) if len(t) >= 2]
    owner = str(lead.get("owner_name") or "")
    owner = re.split(r"[（(]", owner)[0].strip()
    if owner:
        tokens.append(re.split(r"[\s　]+", owner)[0])
    return [t for t in tokens if len(t) >= 2]


def check(draft: dict[str, Any], lead: dict[str, Any], messaging_text: str) -> list[str]:
    """自動で承認してよいかを確かめ、問題を返す。空なら承認してよい。"""
    problems: list[str] = []
    text = f"{draft['subject']}\n{draft['body_final']}"
    left = [p for p in PLACEHOLDERS if p in text]
    if left:
        problems.append(f"書きかけの印が残っています（{'・'.join(left)}）")
    tokens = recipient_tokens(lead)
    if tokens and not any(t in text for t in tokens):
        problems.append(f"相手（{'・'.join(tokens)}）に触れていません")
    allowed = _numbers(_section(messaging_text, "使える実績"))
    for field in ("company", "business", "stores", "employees", "revenue", "memo", "owner_name"):
        allowed |= _numbers(str(lead.get(field) or ""))
    claims = sorted(
        {m.group(0) for m in _CLAIM_RE.finditer(text) if _numbers(m.group(1)) - allowed}
    )
    if claims:
        problems.append(
            "「使える実績」と相手の調査結果にない数字があります（"
            + "・".join(claims)
            + "）。実績や成果の数字は、確かめたものだけを書いてください"
        )
    about = "\n".join(str(lead.get(k) or "") for k in drafts.LEAD_FACTS)
    problems += mailguide.check_numbers(text, messaging_text, about)
    if lead.get("memo") and not leads.uses_grounds(str(draft["body_final"]), lead):
        problems.append(drafts.NO_GROUNDS_USED)
    return problems


def try_approve(conn: sqlite3.Connection, draft_id: int, strategy_dir: Path) -> dict[str, Any]:
    """自動送信モードがオンなら、自動チェックをして承認する。結果を返す。"""
    if not enabled(conn):
        return {"auto_send": False, "auto_approved": False, "auto_check": []}
    d = drafts.get_draft(conn, draft_id)
    lead = dict(conn.execute("SELECT * FROM leads WHERE id = ?", (d["lead_id"],)).fetchone())
    path = strategy_dir / "messaging.md"
    messaging = path.read_text(encoding="utf-8") if path.is_file() else ""
    problems = check(d, lead, messaging)
    if not problems and d["status"] == "draft":
        try:
            drafts.approve(conn, draft_id, actor="auto")
        except Exception as e:  # フォームの文字数超過など。人の承認に回す
            problems = [str(getattr(e, "message", e))]
    conn.execute("UPDATE drafts SET auto_check = ? WHERE id = ?", (" / ".join(problems), draft_id))
    return {"auto_send": True, "auto_approved": not problems, "auto_check": problems}
