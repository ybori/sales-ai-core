#!/bin/sh
# 営業AI の導入（macOS / Linux）。リポジトリの直下で実行する。
# uv を導入し、依存をそろえ、DB を作り、スキルを配置する。
set -eu
cd "$(dirname "$0")/.."

if ! command -v git >/dev/null 2>&1; then
  echo "git が見つかりません。macOS では「xcode-select --install」を実行してから、もう一度試してください。" >&2
  exit 1
fi
if ! command -v uv >/dev/null 2>&1; then
  echo "uv を導入します…"
  curl -LsSf https://astral.sh/uv/install.sh | sh
  PATH="$HOME/.local/bin:$PATH"
  export PATH
fi
uv sync --frozen --no-dev 2>/dev/null || uv sync --no-dev
uv run playwright install chromium
uv run salesai init
echo ""
echo "導入が終わりました。次のコマンドで診断します: uv run salesai doctor"
