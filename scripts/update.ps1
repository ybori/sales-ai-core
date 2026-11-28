# 営業AI の更新（Windows PowerShell）。DB の控えを取ってから、最新版の取得・依存の更新・移行・診断を行う。
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

if (Test-Path "data/salesai.db") {
  uv run salesai backup
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
git pull --ff-only
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
uv sync --frozen --no-dev
if ($LASTEXITCODE -ne 0) { uv sync --no-dev }
uv run playwright install chromium
uv run salesai init
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
uv run salesai doctor
