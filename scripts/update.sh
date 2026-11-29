#!/bin/sh
# 営業AI の更新（macOS / Linux）。DB の控えを取ってから、最新版の取得・依存の更新・移行・診断を行う。
set -eu
cd "$(dirname "$0")/.."
. scripts/env.sh

if [ -f data/salesai.db ]; then
  uv run salesai backup
fi
# ログインを求められて止まらないようにする（非公開のリポジトリで、ログイン情報がないとき）
GIT_TERMINAL_PROMPT=0
export GIT_TERMINAL_PROMPT
if ! command -v git >/dev/null 2>&1; then
  echo "Git がないため、最新版の取得は飛ばします（残りの準備は続けます）。"
elif git pull --ff-only; then
  echo "最新版を取得しました。"
else
  echo ""
  echo "最新版を自動で取得できませんでした（GitHub へのログインが必要か、ネットワークの問題です）。"
  echo "GitHub Desktop でこのフォルダのリポジトリを開き、「Fetch origin」→「Pull origin」を押してください。"
  echo "そのあと、もう一度メニューの 3 を選ぶと、残りの準備（依存の更新・データの移行・診断）が終わります。"
  echo "（データは消えていません。続けて、今のファイルで残りの準備を行います）"
  echo ""
fi
uv sync --frozen --no-dev 2>/dev/null || uv sync --no-dev
uv run salesai browser install
uv run salesai init
uv run salesai doctor
