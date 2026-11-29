# 営業AI の作業フォルダの中だけで動かすための設定（macOS / Linux）。ほかのスクリプトから読み込む:
#   . scripts/env.sh
# uv・Python・一時保存・フォーム用のブラウザを、このフォルダの .tools/ に置く。
# PATH は、このスクリプトを読み込んだ処理の中だけで変える（シェルの設定ファイルは変えない。NFR-11）。
# 読み込む側は、作業フォルダの直下に移ってから読み込むか、SALESAI_ROOT を指定する。
SALESAI_ROOT="${SALESAI_ROOT:-$(pwd)}"
SALESAI_TOOLS="$SALESAI_ROOT/.tools"
export SALESAI_ROOT SALESAI_TOOLS
export PATH="$SALESAI_TOOLS/bin:$PATH"
export UV_CACHE_DIR="$SALESAI_TOOLS/uv-cache"
export UV_PYTHON_INSTALL_DIR="$SALESAI_TOOLS/python"
export UV_PYTHON_BIN_DIR="$SALESAI_TOOLS/python-bin"
export UV_TOOL_DIR="$SALESAI_TOOLS/uv-tools"
export UV_TOOL_BIN_DIR="$SALESAI_TOOLS/bin"
export PLAYWRIGHT_BROWSERS_PATH="$SALESAI_TOOLS/browsers"
