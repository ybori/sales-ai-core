"""リリースの配布物（営業AI 本体）を作る（開発ドキュメント 3.11、T-28）。

    uv run python scripts/build_release.py --out dist [--tag v0.2.0]

- Git で管理しているファイルのうち、利用者に要るものだけを `salesai-<版>.zip` にまとめる
  （テスト・CI の設定・利用者ごとのプロファイル・開発用の道具は入れない）
- 利用者ごとの内容（profile/・profiles/・data/ の中身）や秘密情報らしいファイルが
  入っていたら、作らずに止める
- 実行権限（はじめる-Mac.command・salesai など）を保つ
- `salesai-<版>.zip.sha256` と `release.json`（版・コミット・ファイル数・SHA-256）も出す
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: 配布物に入れないもの（開発用）
EXCLUDE_PREFIXES = (
    "tests/",
    ".github/",
    "profiles/",
    "private/",
    # デスクトップアプリのソース（アプリは別の配布物として作る）
    "app/",
    "scripts/check_app_size.py",
    "scripts/export_public.py",
    "scripts/build_release.py",
    ".pre-commit-config.yaml",
    ".gitleaks.toml",
)
#: 入っていたら止めるもの（利用者ごとの内容・秘密情報。T-28）
_FORBIDDEN = re.compile(
    r"(^|/)(profile/|profiles/|private-terms\.txt$|\.env($|\.)|.*\.(db|sqlite3?|pem|key|p12)$"
    r"|(credentials|secrets?)\.(json|ya?ml|toml|txt|ini|csv)$)",
    re.IGNORECASE,
)
_ALLOWED_DATA = {"data/.gitkeep"}


def project_version(root: Path = ROOT) -> str:
    text = (root / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    if not m:
        raise SystemExit("pyproject.toml の version が読めません")
    return m.group(1)


def tracked_files(root: Path = ROOT) -> list[tuple[str, bool]]:
    """Git で管理しているファイルと、実行権限の有無。"""
    out = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-s", "-z"], capture_output=True, check=True
    ).stdout.decode("utf-8")
    files = []
    for entry in filter(None, out.split("\0")):
        meta, path = entry.split("\t", 1)
        files.append((path, meta.split()[0] == "100755"))
    return sorted(files)


def select(files: list[tuple[str, bool]]) -> list[tuple[str, bool]]:
    return [(p, x) for p, x in files if not p.startswith(EXCLUDE_PREFIXES)]


def problems(paths: list[str]) -> list[str]:
    """配布物に入れてはいけないファイル（T-28）。"""
    bad = []
    for p in paths:
        user_data = p.startswith("data/") and p not in _ALLOWED_DATA
        secret = bool(_FORBIDDEN.search(p)) and not p.startswith("profile.example/")
        if user_data or secret:
            bad.append(p)
    return bad


def build(out_dir: Path, tag: str | None = None, root: Path = ROOT) -> dict[str, object]:
    version = project_version(root)
    if tag is not None and tag != f"v{version}":
        raise SystemExit(f"タグ {tag} と pyproject.toml の版 {version} が合いません")
    init = (root / "src" / "salesai" / "__init__.py").read_text(encoding="utf-8")
    if f'__version__ = "{version}"' not in init:
        raise SystemExit("src/salesai/__init__.py の __version__ が pyproject.toml と合いません")
    files = select(tracked_files(root))
    bad = problems([p for p, _ in files])
    if bad:
        raise SystemExit(f"配布物に入れてはいけないファイルがあります: {bad}")
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"salesai-{version}"
    archive = out_dir / f"{name}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        for path, executable in files:
            info = zipfile.ZipInfo(f"{name}/{path}", date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o100755 if executable else 0o100644) << 16
            z.writestr(info, (root / path).read_bytes())
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (out_dir / f"{name}.zip.sha256").write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
    commit = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    info_json: dict[str, object] = {
        "version": version,
        "commit": commit,
        "archive": archive.name,
        "sha256": digest,
        "files": len(files),
        "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    (out_dir / "release.json").write_text(
        json.dumps(info_json, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return info_json


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="dist")
    parser.add_argument("--tag")
    args = parser.parse_args(argv)
    info = build(Path(args.out), args.tag)
    print(json.dumps(info, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
