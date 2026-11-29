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
