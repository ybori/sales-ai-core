"""公開用のリポジトリに入れる内容を書き出し、利用者固有の情報が含まれていないか確かめる。

  - git で管理しているファイルのうち、profiles/（利用者ごとのプロファイル）を除いて書き出す
  - profiles/*/private-terms.txt に書かれた語（顧客名・参考アカウントなど）が、
    書き出したファイルのどこにも含まれていないことを確かめる。含まれていれば失敗する
  - 履歴は含めない（公開用のリポジトリには、書き出した内容を新しいコミットとして入れる）

使い方:
  python scripts/export_public.py --check        … 検査だけ（CI で使う）
  python scripts/export_public.py <出力先>        … 書き出して検査する
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXCLUDE_PREFIXES = ("profiles/",)


def tracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True, check=True
    ).stdout.decode("utf-8")
    return [p for p in out.split("\0") if p and not p.startswith(EXCLUDE_PREFIXES)]


def private_terms() -> list[str]:
    terms: list[str] = []
    for f in sorted(ROOT.glob("profiles/*/private-terms.txt")):
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                terms.append(line)
    return terms


def find_leaks(files: list[str], terms: list[str], base: Path) -> list[str]:
    leaks: list[str] = []
    for rel in files:
        path = base / rel
        if not path.is_file():
            continue
        data = path.read_bytes()
        for term in terms:
            if term.encode("utf-8").lower() in data.lower() or term.lower() in rel.lower():
                leaks.append(f"{rel}: 「{term}」が含まれています")
    return leaks


def main(argv: list[str]) -> int:
    files = tracked_files()
    terms = private_terms()
    leaks = find_leaks(files, terms, ROOT)
    for leak in leaks:
        print(leak)
    if leaks:
        print(
            f"\n公開できない情報が {len(leaks)} か所にあります。profiles/ に移してください。",
            file=sys.stderr,
        )
        return 1
    if argv and argv[0] != "--check":
        out = Path(argv[0]).resolve()
        if out.exists() and any(out.iterdir()):
            print(f"{out} は空ではありません。空のフォルダを指定してください。", file=sys.stderr)
            return 1
        for rel in files:
            dest = out / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, dest)
        print(f"{len(files)} 個のファイルを {out} に書き出しました（profiles/ は含めていません）。")
    else:
        print(f"公開用の検査: 合格（{len(files)} ファイル、検査した語 {len(terms)} 個）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
