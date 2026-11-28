"""SQLite の接続と、番号付き移行の適用（開発ドキュメント 3.5）。

移行ファイルは salesai/migrations/NNNN_名前.sql。適用済みの番号は schema_migrations に残す。
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from importlib import resources
from pathlib import Path

from salesai.clock import iso, system_clock

_MIGRATION_RE = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


def available_migrations() -> list[tuple[int, str, str]]:
    """(番号, ファイル名, SQL) を番号順に返す。"""
    pkg = resources.files("salesai.migrations")
    found: list[tuple[int, str, str]] = []
    for entry in pkg.iterdir():
        m = _MIGRATION_RE.match(entry.name)
        if m:
            found.append((int(m.group(1)), entry.name, entry.read_text(encoding="utf-8")))
    found.sort()
    numbers = [n for n, _, _ in found]
    if numbers != list(range(1, len(numbers) + 1)):
        raise RuntimeError(f"移行ファイルの番号が連番になっていません: {numbers}")
    return found


def latest_version() -> int:
    return len(available_migrations())


def connect(path: Path | str) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    # 管理画面では1リクエスト1接続で使う。依存性の解決と処理が別スレッドになることがあるため、
    # 同じスレッドの制約は外す（接続を複数スレッドで同時に使うことはしない）
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    return conn


def current_version(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
    ).fetchone()
    if row is None:
        return 0
    v = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
    return int(v or 0)


def migrate(
    conn: sqlite3.Connection, target: int | None = None, now: datetime | None = None
) -> list[int]:
    """未適用の移行を順に適用し、適用した番号を返す。各移行は1つのトランザクションで行う。"""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
    )
    done = current_version(conn)
    applied: list[int] = []
    for number, name, sql in available_migrations():
        if number <= done or (target is not None and number > target):
            continue
        stamp = iso(now or system_clock())
        # 表を作り直す移行は、外部キーを止めてから行う（トランザクションの外でしか切り替えられない）
        fk_off = sql.lstrip().startswith("-- salesai: foreign_keys=off")
        if fk_off:
            conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("BEGIN")
        try:
            for statement in _split_sql(sql):
                conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
                (number, name, stamp),
            )
            if fk_off and conn.execute("PRAGMA foreign_key_check").fetchall():
                raise sqlite3.IntegrityError(f"{name}: 外部キーの整合が取れません")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            if fk_off:
                conn.execute("PRAGMA foreign_keys = ON")
        applied.append(number)
    return applied


def _split_sql(sql: str) -> list[str]:
    """コメント行を除き、; で文に分ける（移行ファイルでは文字列中に ; を使わない）。"""
    lines = [ln for ln in sql.splitlines() if not ln.strip().startswith("--")]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


def open_db(path: Path | str) -> sqlite3.Connection:
    """接続して最新まで移行する。"""
    conn = connect(path)
    migrate(conn)
    return conn


def audit(
    conn: sqlite3.Connection,
    actor: str,
    action: str,
    target: str = "",
    detail: str = "",
    now: datetime | None = None,
) -> None:
    conn.execute(
        "INSERT INTO audit_log(actor, action, target, detail, created_at) VALUES (?, ?, ?, ?, ?)",
        (actor, action, target, detail, iso(now or system_clock())),
    )


def backup(path: Path, out_dir: Path, now: datetime | None = None) -> Path:
    """DB の控えを取る（更新の前に使う）。使用中でも整合した控えになるよう SQLite の機能を使う。"""
    from salesai.errors import SalesAIError

    if not Path(path).exists():
        raise SalesAIError(
            "not_initialized", "DB がありません", hint="salesai init を実行してください"
        )
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = (now or system_clock()).strftime("%Y%m%d-%H%M%S")
    dest = out_dir / f"salesai-{stamp}.db"
    src = sqlite3.connect(str(path))
    dst = sqlite3.connect(str(dest))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return dest
