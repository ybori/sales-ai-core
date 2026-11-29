"""営業の設定（営業ロジック）の書き出し・読み込み（FR-25、FR-26）。

営業ロジック（profile/strategy/ の *.md と文面の型）を1つのファイル（JSON）にまとめ、別の PC や
最初の導入で読み込めるようにする。パスワード・送信の記録・リードは含めない。
確定のたびの控えは、版の写し（profile/versions/v<番号>/、strategy.commit）として作業フォルダに残る。
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from salesai import strategy
from salesai.clock import iso, system_clock
from salesai.errors import ValidationError

FORMAT = "salesai-profile"
FORMAT_VERSION = 1
MAX_BYTES = 2 * 1024 * 1024
MAIN_FILES = ("targeting.md", "messaging.md", "scoring.md", "references.md")
_TEMPLATE_RE = re.compile(r"^templates/[a-z0-9_-]{1,40}\.md$")


def _files(strategy_dir: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for name in MAIN_FILES:
        path = strategy_dir / name
        if path.is_file():
            out[name] = path.read_text(encoding="utf-8")
    for path in sorted((strategy_dir / "templates").glob("*.md")):
        out[f"templates/{path.name}"] = path.read_text(encoding="utf-8")
    return out


def export(strategy_dir: Path, version: int, now: datetime | None = None) -> dict[str, Any]:
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "strategy_version": version,
        "exported_at": iso(now or system_clock()),
        "files": _files(strategy_dir),
    }


def export_name(version: int, now: datetime | None = None) -> str:
    day = (now or system_clock()).strftime("%Y%m%d")
    return f"営業の設定-v{version}-{day}.json"


def write_export(strategy_dir: Path, out_dir: Path, version: int) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / export_name(version)
    data = json.dumps(export(strategy_dir, version), ensure_ascii=False, indent=2)
    path.write_text(data, encoding="utf-8")
    return path


def parse(data: bytes) -> dict[str, str]:
    """読み込むファイルを確かめて、{相対パス: 中身} を返す。"""
    bad = "営業の設定のファイルではありません"
    hint = "営業AI の「営業の設定」の「書き出す」で作ったファイル（.json）を選んでください"
    if len(data) > MAX_BYTES:
        raise ValidationError("profile_too_large", "ファイルが大きすぎます", hint=hint)
    try:
        obj = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValidationError("profile_invalid", bad, hint=hint) from e
    if not isinstance(obj, dict) or obj.get("format") != FORMAT:
        raise ValidationError("profile_invalid", bad, hint=hint)
    if obj.get("format_version") != FORMAT_VERSION:
        raise ValidationError(
            "profile_version",
            "この版の営業AI では読めない形式です",
            hint="営業AI を更新してください",
        )
    files = obj.get("files")
    if not isinstance(files, dict) or not files:
        raise ValidationError("profile_invalid", bad, hint=hint)
    out: dict[str, str] = {}
    for name, text in files.items():
        if not isinstance(name, str) or not isinstance(text, str):
            raise ValidationError("profile_invalid", bad, hint=hint)
        if name not in MAIN_FILES and not _TEMPLATE_RE.match(name):
            raise ValidationError(
                "profile_invalid", f"読み込めないファイル名があります: {name[:60]}", hint=hint
            )
        out[name] = text
    missing = [n for n in MAIN_FILES if n not in out]
    if missing:
        raise ValidationError(
            "profile_invalid", f"足りないファイルがあります: {', '.join(missing)}", hint=hint
        )
    return out


def import_files(
    conn: sqlite3.Connection,
    home: Path,
    strategy_dir: Path,
    data: bytes,
    now: datetime | None = None,
    actor: str = "user",
) -> int | None:
    """読み込んで、営業ロジックの新しい版として確定する。中身が同じなら None。

    検査に通らなければ、元に戻して ValidationError。
    """
    files = parse(data)
    strategy._ensure_clean(conn, home, strategy_dir)
    before = _files(strategy_dir)
    templates = strategy_dir / "templates"

    def write(contents: dict[str, str]) -> None:
        templates.mkdir(parents=True, exist_ok=True)
        for old in templates.glob("*.md"):
            if f"templates/{old.name}" not in contents:
                old.unlink()
        for name, text in contents.items():
            (strategy_dir / name).write_text(text, encoding="utf-8")

    write(files)
    if not strategy.strategy_changes(conn, home, strategy_dir):
        return None
    try:
        return strategy.commit(
            conn, home, strategy_dir, "営業の設定を読み込み", now=now, actor=actor
        )
    except Exception:
        write(before)
        raise
