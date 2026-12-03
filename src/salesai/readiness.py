"""文面を作る前に済ませておく設定（2026-12-03）。

送信者情報を入れる前に作った文面は名乗りがなく、あとで書き直しが要った。提供サービスが空だと、
中身のない宣伝になる。そこで、次がそろうまで文面（下書き）を作らない。リスト集めは止めない。

- 送信者の名前・住所・連絡先（特定電子メール法の表示。送るときにもいる。会社名は任意）
- 営業の設定の「提供サービス」

送信アドレスとテスト送信は、文面作りには要らないので求めない。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from salesai import rules, settings, strategy_form
from salesai.errors import ValidationError

#: テストで切り替える（文面作りそのもののテストでは、設定を済ませていない）
REQUIRED = True


@dataclass(frozen=True)
class Missing:
    """足りない設定と、入れる場所（管理画面の URL）。"""

    text: str
    href: str


def draft_blockers(conn: sqlite3.Connection, strategy_dir: Path) -> list[Missing]:
    """文面を作る前に足りない設定。空なら作ってよい。"""
    if not REQUIRED:
        return []
    out = [
        Missing(f"送信者情報：{p}", "/settings#sender")
        for p in rules.sender_problems(settings.load_send_settings(conn).sender)
    ]
    try:
        services = strategy_form.read(strategy_dir).get("services", [])
    except OSError:
        services = []
    if strategy_form.is_blank("items", services):
        out.append(Missing("営業の設定：「提供サービス」が空です", "/strategy"))
    return out


def require_for_drafts(conn: sqlite3.Connection, strategy_dir: Path) -> None:
    """文面を作る前に呼ぶ。足りなければ作らない（ValidationError）。"""
    missing = draft_blockers(conn, strategy_dir)
    if missing:
        raise ValidationError(
            "not_ready_for_drafts",
            "文面を作る前に必要な設定が済んでいません",
            hint="利用者に、管理画面で次を入れてもらってください（入れるまで文面は作りません）: "
            + " / ".join(m.text for m in missing),
        )
