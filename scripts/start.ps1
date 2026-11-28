# 営業AI をはじめる（Windows）。「はじめる-Windows.bat」から呼ばれる。
# 初回は必要なものを自動で入れ、そのあとメニューを表示する。
param([string]$Choice = "")
$ErrorActionPreference = "Continue"
Set-Location (Join-Path $PSScriptRoot "..")
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:Path = "$env:USERPROFILE\.local\bin;$env:Path"

function Fail($what) {
  Write-Host ""
  Write-Host "うまくいきませんでした: $what"
  Write-Host "この画面の内容を、担当者に送ってください。"
  exit 1
}

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
  Write-Host "git が見つかりません。https://git-scm.com/download/win から入れて、もう一度開いてください。"
  exit 1
}

$ready = $false
if (Get-Command uv -ErrorAction SilentlyContinue) {
  uv run salesai --version *> $null
  $ready = ($LASTEXITCODE -eq 0)
}
if (-not $ready) {
  Write-Host "はじめての準備をしています（数分かかります）…"
  powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\install.ps1"
  if ($LASTEXITCODE -ne 0) { Fail "準備（scripts\install.ps1）" }
  $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

while ($true) {
  if ($Choice) { uv run salesai menu --choice $Choice } else { uv run salesai menu }
  $code = $LASTEXITCODE
  if ($code -eq 10) {
    Write-Host "最新版に更新しています…"
    powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\update.ps1"
    if ($LASTEXITCODE -ne 0) { Fail "更新（scripts\update.ps1）" }
    $Choice = ""
    continue
  }
  if ($code -ne 0) { Fail "メニュー（終了コード $code）" }
  break
}
exit 0
