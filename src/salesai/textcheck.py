"""「営業お断り」の表示の検出。DB や画面に依存しない（formfill.py からも使う）。"""

from __future__ import annotations

import re

#: 「営業お断り」の表記として扱う語句。AI が見落としても、渡された文言からスクリプトが検出する
NO_SOLICIT_PATTERNS = (
    r"営業(目的)?の?(お?電話|ご?連絡|メール|ご?案内|お問い?合わ?せ)?[はを]?(一切)?(お断り|ご遠慮)",
    r"セールス[はを]?(一切)?(お断り|ご遠慮)",
    r"勧誘[はを]?(一切)?(お断り|ご遠慮)",
    r"売り込み[はを]?(一切)?(お断り|ご遠慮)",
    r"営業メール[はを]?(一切)?(お断り|ご遠慮|受け付けておりません)",
    r"営業[^。\n]{0,20}(固く)?お断り",
    r"(広告|宣伝|営業)[^。\n]{0,15}(メール|ご連絡|送信)[^。\n]{0,20}(お断り|ご遠慮|禁止|禁じ|拒否)",
    r"(セールス|勧誘|売り込み)[^。\n]{0,15}(お断り|ご遠慮|禁止|禁じ)",
    r"未承諾(の)?広告[^。\n]{0,20}(お断り|ご遠慮|禁止|禁じ|拒否)",
    r"特定電子メール[^。\n]{0,30}(拒否|お断り)",
)
_NO_SOLICIT_RE = re.compile("|".join(NO_SOLICIT_PATTERNS))


def detect_no_solicit(*texts: str) -> str | None:
    """営業お断りの表記を探し、見つかった文言を返す。"""
    for t in texts:
        m = _NO_SOLICIT_RE.search(t or "")
        if m:
            start = max(0, m.start() - 20)
            return t[start : m.end() + 20].strip()
    return None


__all__ = ["NO_SOLICIT_PATTERNS", "detect_no_solicit"]
