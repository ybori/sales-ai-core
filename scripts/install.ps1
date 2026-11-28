# 営業AI の導入（Windows PowerShell）。リポジトリの直下で実行する。
# uv を導入し、依存をそろえ、DB を作り、スキルを配置する。
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
  Write-Error "git が見つかりません。https://git-scm.com/download/win から導入してから、もう一度試してください。"
  exit 1
}
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
  Write-Host "uv を導入します…"
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}
uv sync --frozen --no-dev
if ($LASTEXITCODE -ne 0) { uv sync --no-dev }
uv run playwright install chromium
uv run salesai init
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host ""
Write-Host "導入が終わりました。次のコマンドで診断します: uv run salesai doctor"
