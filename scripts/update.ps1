# 営業AI の更新（Windows PowerShell）。DB の控えを取ってから、最新版の取得・依存の更新・移行・診断を行う。
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
. (Join-Path $PSScriptRoot "env.ps1")

if (Test-Path "data/salesai.db") {
  uv run salesai backup
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
# ログインを求められて止まらないようにする（Git Credential Manager の画面が出るときは、そこでログインできる）
$env:GIT_TERMINAL_PROMPT = "0"
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
  Write-Host "Git がないため、最新版の取得は飛ばします（残りの準備は続けます）。"
} else {
git pull --ff-only
if ($LASTEXITCODE -eq 0) {
  Write-Host "最新版を取得しました。"
} else {
  Write-Host ""
  Write-Host "最新版を自動で取得できませんでした（GitHub へのログインが必要か、ネットワークの問題です）。"
  Write-Host "GitHub Desktop でこのフォルダのリポジトリを開き、「Fetch origin」→「Pull origin」を押してください。"
  Write-Host "そのあと、もう一度メニューの 3 を選ぶと、残りの準備（依存の更新・データの移行・診断）が終わります。"
  Write-Host "（データは消えていません。続けて、今のファイルで残りの準備を行います）"
  Write-Host ""
}
}
uv sync --frozen --no-dev
if ($LASTEXITCODE -ne 0) { uv sync --no-dev }
uv run salesai browser install
uv run salesai init
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
uv run salesai doctor
