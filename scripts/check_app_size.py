"""アプリ本体の大きさを確かめる（NFR-13：15MB 以下）。CI のアプリのビルドの後で使う。

使い方: python scripts/check_app_size.py <.app のフォルダ か インストーラーのファイル> [...]
"""

from __future__ import annotations

import sys
from pathlib import Path

LIMIT = 15 * 1024 * 1024


def size_of(path: Path) -> int:
    if path.is_dir():
        return sum(p.stat().st_size for p in path.rglob("*") if p.is_file() and not p.is_symlink())
    return path.stat().st_size


def main(argv: list[str] | None = None) -> int:
    paths = [Path(a) for a in (sys.argv[1:] if argv is None else argv)]
    if not paths:
        print("確かめるアプリが見つかりません（ビルドの結果を渡してください）")
        return 1
    bad = 0
    for path in paths:
        size = size_of(path)
        ok = size <= LIMIT
        bad += not ok
        mark = "OK" if ok else "大きすぎます"
        print(f"{path.name}: {size / 1024 / 1024:.1f}MB（上限 15MB）{mark}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
