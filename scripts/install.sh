#!/bin/sh
# 営業AI の導入（macOS / Linux）。リポジトリの直下で実行する。
# uv を導入し、依存をそろえ、フォーム用のブラウザを入れ、DB を作り、スキルを配置する。
# すべてこのフォルダの .tools/ に置き、PATH やシェルの設定は変えない（NFR-11）。Git は要らない（NFR-12）。
set -eu
cd "$(dirname "$0")/.."
. scripts/env.sh

# [[step:…]] の行は、アプリの「初回の準備」の画面が進み具合を表示するための目印
echo "[[step:uv]]"
# PC に元からある uv は使わない（古い版や、Apple シリコンの Mac に Intel 用の uv が入っていると、
# Intel 用の Python が入ってしまうため）。いつもこのフォルダの uv を使う
if [ ! -x "$SALESAI_TOOLS/bin/uv" ]; then
  echo "uv を導入します（このフォルダの .tools/bin に入れます）…"
  mkdir -p "$SALESAI_TOOLS/bin"
  # UV_UNMANAGED_INSTALL：指定した場所に入れ、PATH やシェルの設定ファイルを変えない
  curl -LsSf https://astral.sh/uv/install.sh | env UV_UNMANAGED_INSTALL="$SALESAI_TOOLS/bin" sh
fi
echo "[[step:deps]]"
uv sync --frozen --no-dev 2>/dev/null || uv sync --no-dev
echo "[[step:browser]]"
uv run salesai browser install
echo "[[step:init]]"
uv run salesai init
# 導入に使った一時保存を整理する（.venv はそのまま動く）
uv cache prune --ci >/dev/null 2>&1 || true
echo ""
echo "導入が終わりました。次のコマンドで診断します: ./salesai doctor"
