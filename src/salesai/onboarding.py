"""はじめの準備（初めて使う人が、迷わずに使い始められるようにする手順）。

手順が済んだかは、いまの状態から決める（利用条件・AI ツール・営業の設定・メールの文面・リスト・
送信の準備・毎晩の準備）。「あとで」にできる手順は、飛ばしたことを残す。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from salesai import settings as settings_mod

#: （キー, 名前, 説明, あとでにできるか）
STEPS: tuple[tuple[str, str, str, bool], ...] = (
    ("terms", "利用条件に同意", "使う前に読んで同意します", False),
    (
        "ai",
        "AI ツールをつなぐ",
        "リスト集めと文面作りに、あなたの Claude Code か Codex を使います",
        False,
    ),
    (
        "strategy",
        "営業の設定を AI と決める",
        "自社のこと・狙う相手・探し方を、話しながら決めます",
        False,
    ),
    (
        "mail",
        "メールの文面を AI と決める",
        "送られる形の見本を見ながら、AI と話して決めます",
        False,
    ),
    ("collect", "リストを集める", "送信アドレスがなくても集められます", True),
    ("sending", "送信者情報と送信アドレス", "送るときに必要です", True),
    (
        "nightly",
        "毎晩の準備",
        "AI が毎晩リストを集めて文面を作り、朝は確かめて送るだけにします",
        True,
    ),
)
SKIP_KEY = "onboard_skipped"
MAIL_KEY = "onboard_mail"
NIGHTLY_KEY = "onboard_nightly"


def _skipped(conn: sqlite3.Connection) -> set[str]:
    return {k for k in (settings_mod.get(conn, SKIP_KEY) or "").split(",") if k}


def skip(conn: sqlite3.Connection, key: str) -> None:
    if key not in {k for k, _n, _d, can in STEPS if can}:
        return
    keys = _skipped(conn) | {key}
    settings_mod.set_value(conn, SKIP_KEY, ",".join(sorted(keys)))


def mark(conn: sqlite3.Connection, key: str) -> None:
    """済んだことを残す（メールの文面を確かめた・毎晩の準備を決めた）。"""
    settings_mod.set_value(conn, key, "1")


def _strategy_done(conn: sqlite3.Connection, strategy_dir: Path) -> bool:
    from salesai import strategy, strategy_form

    values = strategy_form.read(strategy_dir)
    blank = set(strategy_form.blanks(values))
    return strategy.current_version(conn) >= 2 and "自社の事業内容" not in blank


def steps(conn: sqlite3.Connection, strategy_dir: Path) -> list[dict[str, Any]]:
    """手順ごとの状態（done：済んだ / skipped：あとで / now：今の手順）。"""
    from salesai import terms

    done = {
        "terms": terms.agreed(conn),
        "ai": bool(settings_mod.get(conn, "ai_tool")),
        "strategy": _strategy_done(conn, strategy_dir),
        "mail": settings_mod.get(conn, MAIL_KEY) == "1",
        "collect": bool(conn.execute("SELECT 1 FROM leads LIMIT 1").fetchone()),
        "sending": settings_mod.setup_complete(conn),
        "nightly": settings_mod.get(conn, NIGHTLY_KEY) == "1",
    }
    if settings_mod.setup_complete(conn) and conn.execute("SELECT 1 FROM sends LIMIT 1").fetchone():
        # はじめの準備ができる前から使っている人（もう送っている）には、残りを求めない
        done["mail"] = done["nightly"] = True
    skipped = _skipped(conn)
    out = []
    now_set = False
    for i, (key, name, desc, can_skip) in enumerate(STEPS, start=1):
        is_done = done[key]
        is_skipped = not is_done and key in skipped
        is_now = not now_set and not is_done and not is_skipped
        now_set = now_set or is_now
        out.append(
            {
                "n": i,
                "key": key,
                "name": name,
                "desc": desc,
                "can_skip": can_skip,
                "done": is_done,
                "skipped": is_skipped,
                "now": is_now,
            }
        )
    return out


def progress(conn: sqlite3.Connection, strategy_dir: Path) -> tuple[int, int, bool]:
    """（済んだ数, 全部の数, すべて済んだか）。「あとで」にした手順は済んだと数える。"""
    st = steps(conn, strategy_dir)
    finished = sum(1 for s in st if s["done"] or s["skipped"])
    return finished, len(st), finished == len(st)
