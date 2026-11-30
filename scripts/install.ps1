# 営業AI の導入（Windows PowerShell）。リポジトリの直下で実行する。
# uv を導入し、依存をそろえ、フォーム用のブラウザを入れ、DB を作り、スキルを配置する。
# すべてこのフォルダの .tools\ に置き、PATH やユーザーの環境変数は変えない（NFR-11）。Git は要らない（NFR-12）。
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
. (Join-Path $PSScriptRoot "env.ps1")

# [[step:…]] の行は、アプリの「初回の準備」の画面が進み具合を表示するための目印
Write-Host "[[step:uv]]"
# PC に元からある uv は使わない（古い版や、ほかの機種用の uv が入っていることがあるため）。
# いつもこのフォルダの uv を使う
if (-not (Test-Path (Join-Path $env:SALESAI_TOOLS "bin\uv.exe"))) {
  Write-Host "uv を導入します（このフォルダの .tools\bin に入れます）…"
  New-Item -ItemType Directory -Force -Path (Join-Path $env:SALESAI_TOOLS "bin") | Out-Null
  # UV_UNMANAGED_INSTALL：指定した場所に入れ、PATH やユーザーの環境変数を変えない
  $env:UV_UNMANAGED_INSTALL = Join-Path $env:SALESAI_TOOLS "bin"
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  Remove-Item Env:UV_UNMANAGED_INSTALL
}
Write-Host "[[step:deps]]"
uv sync --frozen --no-dev
if ($LASTEXITCODE -ne 0) { uv sync --no-dev }
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "[[step:browser]]"
uv run salesai browser install
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "[[step:init]]"
uv run salesai init
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
# 導入に使った一時保存を整理する（.venv はそのまま動く）。失敗しても導入は終わっているので止めない。
# Windows PowerShell 5.1 では、"Stop" のままコマンドのエラー出力を捨てると、ただのメッセージでも
# エラーとして止まるため、この1行だけ "Continue" にする
$ErrorActionPreference = "Continue"
uv cache prune --ci 2>&1 | Out-Null
$ErrorActionPreference = "Stop"
Write-Host ""
Write-Host "導入が終わりました。次のコマンドで診断します: .\salesai.cmd doctor"
exit 0
