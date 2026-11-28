@echo off
rem Start "sales-ai" on Windows. Double-click this file.
rem The first run installs what is needed (a few minutes), then shows the menu.
chcp 65001 >nul
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\start.ps1" %*
if errorlevel 1 pause
