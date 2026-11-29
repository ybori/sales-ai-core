"""営業AI の自動更新（毎日の定期実行の最初に呼ぶ）。人がいなくても安全に終わるようにする。

    uv run --no-project python scripts/auto_update.py

1. 最新版があるかを確かめる（git fetch）。なければ何もしない
2. このフォルダに独自の変更（コミットや、管理しているファイルの書き換え）があれば更新しない
3. DB の控えを取り、最新版を取り込む（早送りだけ）
4. 依存を更新する。失敗したら（Windows で管理画面が開いているときなど）元の版に戻す
5. DB の移行とスキルの配置をやり直す

最後の行に、結果を JSON で出す: {"updated": bool, "from": "...", "to": "...", "message": "..."}
営業AI の利用者のデータ（data/、profile/）は git の管理外なので、このスクリプトは触れない。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
#: テストでは、uv の代わりのコマンドを JSON の配列で渡す
UV_ENV = "SALESAI_UV_CMD"


def _uv() -> list[str]:
    if os.environ.get(UV_ENV):
        return list(json.loads(os.environ[UV_ENV]))
    found = shutil.which("uv") or str(Path.home() / ".local" / "bin" / "uv")
    return [found]


def _run(args: list[str], root: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run(
        args, cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env
    )


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return _run(["git", *args], root)


def update(root: Path = ROOT) -> dict[str, object]:
    head = _git(root, "rev-parse", "HEAD").stdout.strip()
    result: dict[str, object] = {"updated": False, "from": head[:7], "to": head[:7]}
    if not head:
        return {
            **result,
            "message": "ZIP などで受け取った版（git の管理下にない）のため、自動では更新しません。"
            "新しい版は担当者から受け取ってください",
        }
    if _git(root, "rev-parse", "--abbrev-ref", "@{u}").returncode != 0:
        return {**result, "message": "取得元のブランチが決まっていないため、自動では更新しません"}
    if _git(root, "fetch", "--quiet").returncode != 0:
        return {
            **result,
            "message": "最新版を確かめられませんでした（GitHub へのログインかネットワークの問題）。"
            "GitHub Desktop で「Fetch origin」→「Pull origin」を押してから、"
            "「はじめる」のメニュー 3 で更新してください",
        }
    behind = int(_git(root, "rev-list", "--count", "HEAD..@{u}").stdout.strip() or 0)
    if behind == 0:
        return {**result, "message": "最新版です"}
    ahead = int(_git(root, "rev-list", "--count", "@{u}..HEAD").stdout.strip() or 0)
    if ahead:
        return {
            **result,
            "message": "このフォルダに独自のコミットがあるため、自動では更新しません"
            "（「はじめる」のメニュー 3 か GitHub Desktop で更新してください）",
        }
    changed = _git(root, "status", "--porcelain", "--untracked-files=no").stdout.strip()
    if changed:
        files = ", ".join(line[3:] for line in changed.splitlines()[:5])
        return {
            **result,
            "message": f"書き換えられたファイルがあるため、自動では更新しません（{files}）",
        }
    uv = _uv()
    if (root / "data" / "salesai.db").is_file():
        backup = _run([*uv, "run", "salesai", "backup"], root)
        if backup.returncode != 0:
            return {**result, "message": "DB の控えを取れなかったため、更新を見送りました"}
    if _git(root, "merge", "--ff-only", "--quiet", "@{u}").returncode != 0:
        return {**result, "message": "最新版を取り込めませんでした（早送りできません）"}
    new_head = _git(root, "rev-parse", "HEAD").stdout.strip()
    sync = _run([*uv, "sync", "--frozen", "--no-dev"], root)
    if sync.returncode != 0:
        sync = _run([*uv, "sync", "--no-dev"], root)
    if sync.returncode != 0:
        # コードと依存が食い違ったまま動かさない（管理していないファイルは消さない）
        _git(root, "reset", "--hard", "--quiet", head)
        _run([*uv, "sync", "--frozen", "--no-dev"], root)
        return {
            **result,
            "message": "依存の更新に失敗したため、元の版に戻しました。"
            "管理画面を閉じてから、「はじめる」のメニュー 3 で更新してください",
        }
    notes = []
    if _run([*uv, "run", "playwright", "install", "chromium"], root).returncode != 0:
        notes.append("ブラウザ（フォーム送信用）の更新に失敗しました")
    if _run([*uv, "run", "salesai", "init"], root).returncode != 0:
        notes.append(
            "DB の移行かスキルの配置に失敗しました（「はじめる」のメニュー 4 で診断してください）"
        )
    message = f"最新版に更新しました（{behind} 件の変更）"
    if notes:
        message += "。ただし、" + "。".join(notes)
    return {"updated": True, "from": head[:7], "to": new_head[:7], "message": message}


def main() -> int:
    out = update()
    print(out["message"])
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
