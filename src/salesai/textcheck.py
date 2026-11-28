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
#: 見つけた語句の直後がこれなら、表示が「ない」ことを書いた文として扱う
#: （例「営業お断りの表記は確認されなかった」「営業お断り表示：なし」）。同じ文の中だけを見る
_NEGATED_RE = re.compile(
    r"^[^。\n]{0,16}?(なし|無し|ない|無い|なかった|ありません|ませんでした|見当たら|見つから|"
    r"確認され(ず|な)|確認でき(ず|な)|未確認|記載は?(なし|ない))"
)
#: 見つけた語句の直前がこれなら、表示が「ない」ことを書いた文として扱う（例「有無：なし」）
_NEGATED_BEFORE_RE = re.compile(r"(有無|なし|無し)[\s:：、]*$")


def detect_no_solicit(*texts: str) -> str | None:
    """営業お断りの表記を探し、見つかった文言を返す。

    「営業お断りの表記はない」のように、表示がないことを書いた文は拾わない。
    """
    for t in texts:
        t = t or ""
        for m in _NO_SOLICIT_RE.finditer(t):
            after = t[m.end() : m.end() + 24]
            before = t[max(0, m.start() - 8) : m.start()]
            if _NEGATED_RE.match(after) or _NEGATED_BEFORE_RE.search(before):
                continue
            start = max(0, m.start() - 20)
            return t[start : m.end() + 20].strip()
    return None


__all__ = ["NO_SOLICIT_PATTERNS", "detect_no_solicit"]
