#!/bin/sh
# 営業AI の更新（macOS / Linux）。DB の控えを取ってから、最新版の取得・依存の更新・移行・診断を行う。
set -eu
cd "$(dirname "$0")/.."

if [ -f data/salesai.db ]; then
  uv run salesai backup
fi
git pull --ff-only
uv sync --frozen --no-dev 2>/dev/null || uv sync --no-dev
uv run playwright install chromium
uv run salesai init
uv run salesai doctor
