# 営業AI の作業フォルダの中だけで動かすための設定（Windows）。ほかのスクリプトから読み込む:
#   . (Join-Path $PSScriptRoot "env.ps1")
# uv・Python・一時保存・フォーム用のブラウザを、このフォルダの .tools\ に置く。
# PATH は、この処理の中だけで変える（ユーザーの環境変数は変えない。NFR-11）。
$env:SALESAI_ROOT = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$env:SALESAI_TOOLS = Join-Path $env:SALESAI_ROOT ".tools"
$env:Path = "$(Join-Path $env:SALESAI_TOOLS 'bin');$env:Path"
$env:UV_CACHE_DIR = Join-Path $env:SALESAI_TOOLS "uv-cache"
$env:UV_PYTHON_INSTALL_DIR = Join-Path $env:SALESAI_TOOLS "python"
$env:UV_PYTHON_BIN_DIR = Join-Path $env:SALESAI_TOOLS "python-bin"
$env:UV_TOOL_DIR = Join-Path $env:SALESAI_TOOLS "uv-tools"
$env:UV_TOOL_BIN_DIR = Join-Path $env:SALESAI_TOOLS "bin"
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $env:SALESAI_TOOLS "browsers"
# 利用者の PC では、開発用の道具（検査・テスト）を入れず、PC に元からある Python も使わない
# （uv が .tools\python に入れた Python だけを使う。PC の Python を消したり上げたりしても壊れない）
$env:UV_NO_DEV = "1"
$env:UV_MANAGED_PYTHON = "1"
# CI で確かめている版（.github/workflows）。新しすぎる版は、部品の用意が追いつかないことがある
$env:UV_PYTHON = "3.12"
