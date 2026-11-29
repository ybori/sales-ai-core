---
name: update
description: 営業AIを最新版に更新する。DBの控えを取ってから、最新版の取得、依存の更新、DBの移行、スキルの再配置、診断を行う。データは消えない。「アップデートして」「最新版にして」と言われたときに使う。
---

# 更新

毎日の定期実行は、管理画面の「設定」→「定期実行」で自動更新がオンなら、最初に最新版を確かめて更新する
（`scripts/auto_update.py`。公開リリースから取得し、照合できないときや依存の更新に失敗したときは、元の版のまま残す）。
ここでは、人に頼まれて今すぐ更新するときの手順を書く。

## 作業フォルダに `.git` がないとき（アプリや配布物で入れた場合）

1. 管理画面（`salesai ui`）が動いていたら止める。
2. `uv run python scripts/auto_update.py` を実行する。最初の行に結果（「最新版です」「最新版（…）に更新しました」など）が出る。
3. 失敗したら、表示されたメッセージをそのまま伝える。DB の控えは `data/backups/` にある。
4. `uv run salesai doctor` で診断し、更新後のバージョン（`uv run salesai --version`）を伝える。管理画面を起動し直す。

## 作業フォルダに `.git` があるとき

1. 管理画面（`salesai ui`）が動いていたら止める。
2. 更新スクリプトを実行する。
   - macOS: `sh scripts/update.sh`
   - Windows（PowerShell）: `powershell -ExecutionPolicy Bypass -File scripts/update.ps1`
   - スクリプトは次を順に行う:
     1. `data/salesai.db` の控えを `data/backups/` に取る
     2. `git pull --ff-only` で最新版を取得する（`profile/strategy/` の変更は残る）
     3. `uv sync` で依存を更新する
     4. `uv run salesai init` で DB を移行し、スキルを配置し直す
     5. `uv run salesai doctor` で診断する
3. 失敗したら:
   - `git pull` が止まったときは、表示されたメッセージをそのまま伝える。`profile/strategy/` 以外の変更があると更新できないので、変更を残すか捨てるかテスターに確認する。
   - DB の移行に失敗したときは、`data/backups/` の控えから戻せることを伝える。
4. 診断結果と、更新後のバージョン（`uv run salesai --version`）を伝える。管理画面を起動し直す（`uv run salesai ui`）。
