"""作業フォルダの中だけで動かすための設定（NFR-11）。

uv・Python・一時保存・フォーム用のブラウザは、作業フォルダの `.tools/` に置く。
導入スクリプトと入口（`salesai`・`salesai.cmd`）は環境変数でそこを指す。
AI ツールが `uv run salesai` を直接呼んだときにも、フォーム用のブラウザは作業フォルダのものを使う。
"""

from __future__ import annotations

import os
from collections.abc import MutableMapping
from pathlib import Path

TOOLS_DIR = ".tools"


def tools_dir(home: Path) -> Path:
    return home / TOOLS_DIR


def browsers_dir(home: Path) -> Path:
    return tools_dir(home) / "browsers"


def apply_env(home: Path, environ: MutableMapping[str, str] | None = None) -> None:
    """作業フォルダにブラウザが入っていれば、そこを使うようにする（環境変数が指定済みなら変えない）。

    以前の導入でホームのキャッシュに入れたブラウザしかない利用者は、そのまま使える。
    """
    env = os.environ if environ is None else environ
    if not env.get("PLAYWRIGHT_BROWSERS_PATH") and browsers_dir(home).is_dir():
        env["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers_dir(home))
