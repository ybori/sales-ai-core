#!/bin/bash
# 営業AI をはじめる（macOS）。このファイルをダブルクリックしてください。
# 初回は必要なものを自動で入れ（数分かかります）、そのあとメニューを表示します。
cd "$(dirname "$0")" || exit 1
export PATH="$HOME/.local/bin:$PATH"

fail() {
  echo ""
  echo "うまくいきませんでした: $1"
  echo "この画面の内容を、担当者に送ってください。"
  read -r -p "Enter を押すと閉じます" _
  exit 1
}

if ! command -v git >/dev/null 2>&1; then
  echo "git を入れる画面が開きます。「インストール」を押し、終わったらもう一度このファイルを開いてください。"
  xcode-select --install >/dev/null 2>&1
  read -r -p "Enter を押すと閉じます" _
  exit 1
fi

if ! command -v uv >/dev/null 2>&1 || ! uv run salesai --version >/dev/null 2>&1; then
  echo "はじめての準備をしています（数分かかります）…"
  sh scripts/install.sh || fail "準備（scripts/install.sh）"
fi

while true; do
  uv run salesai menu "$@"
  code=$?
  if [ "$code" -eq 10 ]; then
    echo "最新版に更新しています…"
    sh scripts/update.sh || fail "更新（scripts/update.sh）"
    set --
    continue
  fi
  [ "$code" -eq 0 ] || fail "メニュー（終了コード $code）"
  break
done
