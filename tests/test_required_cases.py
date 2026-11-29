"""必須ケース（開発ドキュメント 5章の T-01〜T-28）が、すべて自動テストになっているか（#47）。

テストの名前（test_t01_…）か、テストの説明（「T-01」）で、どの必須ケースを確かめているかを示す。
アプリ（Rust）のテストは app/src-tauri/src の中を探す。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def required_cases() -> list[str]:
    text = (ROOT / "docs" / "development.md").read_text("utf-8")
    return sorted(set(re.findall(r"^\| (T-\d{2}) \|", text, re.MULTILINE)))


def covered() -> set[str]:
    found: set[str] = set()
    files = [
        *ROOT.joinpath("tests").glob("*.py"),
        *ROOT.joinpath("app", "src-tauri", "src").glob("*.rs"),
    ]
    for path in files:
        text = path.read_text("utf-8")
        found.update(re.findall(r"\bT-\d{2}\b", text))
        found.update(
            f"T-{n}" for n in re.findall(r"\bfn t(\d{2})_|def test_t(\d{2})_", text) for n in n if n
        )
    return found


def test_every_required_case_has_a_test() -> None:
    cases = required_cases()
    assert len(cases) == 28 and cases[0] == "T-01" and cases[-1] == "T-28"
    missing = [c for c in cases if c not in covered() - {""}]
    assert missing == [], f"自動テストのない必須ケース: {missing}"
