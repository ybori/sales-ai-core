"""営業の設定（文面の型・狙う相手・採点）の改善案。

週次の振り返りで AI が strategy/ を書き換えたら、確定せずに改善案として取っておき、strategy/ は
今の版に戻す（人の保存や、次の文面作りに、確定していない変更を混ぜない）。
人が管理画面で差分を見て「この内容で更新する」を押したときだけ、新しい版として確定する。
AI 用の確定のコマンドはない（AI は改善案を出すところまで）。
"""

from __future__ import annotations

import difflib
import json
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from salesai import strategy
from salesai.clock import iso, system_clock
from salesai.db import audit
from salesai.errors import NotFoundError, StateError, ValidationError

NOTE_MAX = 300


def _restore(home: Path, strategy_dir: Path, version: int) -> None:
    """strategy/ を、今の版の写しに戻す。"""
    snap = strategy.snapshot_dir(home, version)
    if strategy_dir.exists():
        shutil.rmtree(strategy_dir)
    strategy._write_snapshot(snap, strategy_dir)


def propose(
    conn: sqlite3.Connection,
    home: Path,
    strategy_dir: Path,
    note: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """strategy/ の確定していない変更を、改善案として取っておき、strategy/ を今の版に戻す。"""
    note = " ".join(note.split())
    if not note:
        raise ValidationError("note_required", "改善案の説明（--note）を書いてください")
    if len(note) > NOTE_MAX:
        raise ValidationError("note_too_long", f"改善案の説明は {NOTE_MAX} 文字までにしてください")
    errors = strategy.validate_dir(strategy_dir)
    if errors:
        raise ValidationError(
            "strategy_invalid",
            "営業ロジックの形式が不正です",
            hint=" / ".join(errors),
            details=errors,
        )
    strategy.ensure_baseline(conn, home, now)
    changed = strategy.strategy_changes(conn, home, strategy_dir)
    if not changed:
        raise StateError("no_changes", "strategy/ に変更がありません")
    files: dict[str, str | None] = {}
    for path in changed:
        rel = path.removeprefix("strategy/")
        target = strategy_dir / rel
        files[rel] = target.read_text(encoding="utf-8") if target.is_file() else None
    stamp = iso(now or system_clock())
    base = strategy.current_version(conn)
    # 新しい改善案が出たら、前の案は置き換わる（見るのは、いちばん新しい1つだけ）
    conn.execute(
        "UPDATE strategy_proposals SET status = 'replaced', decided_at = ?"
        " WHERE status = 'pending'",
        (stamp,),
    )
    cur = conn.execute(
        "INSERT INTO strategy_proposals(note, base_version, files, status, created_at)"
        " VALUES (?, ?, ?, 'pending', ?)",
        (note, base, json.dumps(files, ensure_ascii=False), stamp),
    )
    _restore(home, strategy_dir, base)
    audit(conn, "ai", "strategy.propose", f"proposal:{cur.lastrowid}", note, now=now)
    return get(conn, int(cur.lastrowid or 0))


def _row(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["files"] = json.loads(d["files"])
    return d


def get(conn: sqlite3.Connection, proposal_id: int) -> dict[str, Any]:
    r = conn.execute("SELECT * FROM strategy_proposals WHERE id = ?", (proposal_id,)).fetchone()
    if r is None:
        raise NotFoundError("proposal_not_found", f"改善案 id={proposal_id} はありません")
    return _row(r)


def pending(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """まだ決めていない改善案（いちばん新しい1つ）。今の版が変わっていたら、古い案として外す。"""
    r = conn.execute(
        "SELECT * FROM strategy_proposals WHERE status = 'pending' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if r is None:
        return None
    if int(r["base_version"]) != strategy.current_version(conn):
        conn.execute(
            "UPDATE strategy_proposals SET status = 'stale', decided_at = ? WHERE id = ?",
            (iso(system_clock()), r["id"]),
        )
        return None
    return _row(r)


def diff(home: Path, proposal: dict[str, Any]) -> list[dict[str, Any]]:
    """ファイルごとの差分（行ごとに、足した・消した・そのまま）。"""
    snap = strategy.snapshot_dir(home, int(proposal["base_version"]))
    out = []
    for rel, text in sorted(proposal["files"].items()):
        old_path = snap / rel
        old = old_path.read_text(encoding="utf-8") if old_path.is_file() else ""
        lines = []
        for line in difflib.unified_diff(
            old.splitlines(), (text or "").splitlines(), lineterm="", n=1
        ):
            if line.startswith(("---", "+++")):
                continue
            kind = (
                "hunk" if line.startswith("@@") else {"+": "add", "-": "del"}.get(line[:1], "keep")
            )
            lines.append({"kind": kind, "text": "…" if kind == "hunk" else line[1:]})
        out.append({"file": rel, "deleted": text is None, "lines": lines})
    return out


def apply(
    conn: sqlite3.Connection,
    home: Path,
    strategy_dir: Path,
    proposal_id: int,
    now: datetime | None = None,
    actor: str = "user",
) -> int:
    """改善案を新しい版として確定する（人が管理画面で押したときだけ呼ぶ）。新しい版の番号を返す。"""
    p = get(conn, proposal_id)
    if p["status"] != "pending":
        raise StateError("proposal_closed", "この改善案は、もう決まっています")
    if int(p["base_version"]) != strategy.current_version(conn):
        raise StateError(
            "proposal_stale",
            "営業の設定が、この改善案を作ったあとに変わりました",
            hint="次の振り返りで、新しい改善案が出ます",
        )
    strategy._ensure_clean(conn, home, strategy_dir)
    for rel, text in p["files"].items():
        target = strategy_dir / rel
        if text is None:
            target.unlink(missing_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
    try:
        version = strategy.commit(
            conn, home, strategy_dir, f"改善案：{p['note']}", now=now, actor=actor
        )
    except Exception:
        _restore(home, strategy_dir, int(p["base_version"]))
        raise
    conn.execute(
        "UPDATE strategy_proposals SET status = 'applied', applied_version = ?, decided_at = ?"
        " WHERE id = ?",
        (version, iso(now or system_clock()), proposal_id),
    )
    return version


def dismiss(
    conn: sqlite3.Connection, proposal_id: int, now: datetime | None = None, actor: str = "user"
) -> None:
    p = get(conn, proposal_id)
    if p["status"] != "pending":
        raise StateError("proposal_closed", "この改善案は、もう決まっています")
    conn.execute(
        "UPDATE strategy_proposals SET status = 'dismissed', decided_at = ? WHERE id = ?",
        (iso(now or system_clock()), proposal_id),
    )
    audit(conn, actor, "strategy.proposal_dismiss", f"proposal:{proposal_id}", now=now)
