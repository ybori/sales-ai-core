# 営業AI の導入（Windows PowerShell）。リポジトリの直下で実行する。
# uv を導入し、依存をそろえ、フォーム用のブラウザを入れ、DB を作り、スキルを配置する。
# すべてこのフォルダの .tools\ に置き、PATH やユーザーの環境変数は変えない（NFR-11）。Git は要らない（NFR-12）。
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
. (Join-Path $PSScriptRoot "env.ps1")

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
  Write-Host "uv を導入します（このフォルダの .tools\bin に入れます）…"
  New-Item -ItemType Directory -Force -Path (Join-Path $env:SALESAI_TOOLS "bin") | Out-Null
  # UV_UNMANAGED_INSTALL：指定した場所に入れ、PATH やユーザーの環境変数を変えない
  $env:UV_UNMANAGED_INSTALL = Join-Path $env:SALESAI_TOOLS "bin"
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  Remove-Item Env:UV_UNMANAGED_INSTALL
}
uv sync --frozen --no-dev
if ($LASTEXITCODE -ne 0) { uv sync --no-dev }
uv run salesai browser install
uv run salesai init
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
# 導入に使った一時保存を整理する（.venv はそのまま動く）
uv cache prune --ci *> $null
Write-Host ""
Write-Host "導入が終わりました。次のコマンドで診断します: .\salesai.cmd doctor"
