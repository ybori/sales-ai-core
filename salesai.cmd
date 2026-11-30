@echo off
rem salesai command entry (Windows). Same as "uv run salesai ...".
rem Uses uv in this folder's .tools\bin even when uv is not on PATH. Example: salesai.cmd doctor
setlocal
set "SALESAI_ROOT=%~dp0"
set "SALESAI_ROOT=%SALESAI_ROOT:~0,-1%"
set "SALESAI_TOOLS=%SALESAI_ROOT%\.tools"
set "PATH=%SALESAI_TOOLS%\bin;%PATH%"
set "UV_CACHE_DIR=%SALESAI_TOOLS%\uv-cache"
set "UV_PYTHON_INSTALL_DIR=%SALESAI_TOOLS%\python"
set "UV_PYTHON_BIN_DIR=%SALESAI_TOOLS%\python-bin"
set "UV_TOOL_DIR=%SALESAI_TOOLS%\uv-tools"
set "UV_TOOL_BIN_DIR=%SALESAI_TOOLS%\bin"
set "PLAYWRIGHT_BROWSERS_PATH=%SALESAI_TOOLS%\browsers"
rem No dev tools, and only the Python that uv put in .tools\python
set "UV_NO_DEV=1"
set "UV_MANAGED_PYTHON=1"
set "UV_PYTHON=3.12"
uv run --project "%SALESAI_ROOT%" salesai %*
exit /b %ERRORLEVEL%
