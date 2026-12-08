@echo off
setlocal
title wallet_engine - collision engine + dashboard

REM ===================================================================
REM  wallet_engine one-click launcher (copy inside the engine folder)
REM
REM  Starts the engine with the observability dashboard and opens the
REM  dashboard in your default browser. Press Ctrl+C in the console to
REM  stop the engine.
REM
REM  Clash and the system proxy are NOT modified. The engine connects
REM  directly.
REM
REM  NOTE: this file must stay ASCII-only. cmd.exe reads batch files in
REM  the system code page, so non-ASCII characters here would be parsed
REM  as commands.
REM ===================================================================

set "ENGINE_DIR=%~dp0"

if not exist "%ENGINE_DIR%engine\cli.py" (
    echo [ERROR] engine not found at: %ENGINE_DIR%
    echo         Adjust ENGINE_DIR in this script.
    pause
    exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%ENGINE_DIR%launch.ps1" -Engine "%ENGINE_DIR%"

endlocal
