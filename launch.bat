@echo off
setlocal EnableDelayedExpansion
title wallet_engine - collision engine + dashboard

REM ===================================================================
REM  wallet_engine one-click launcher
REM
REM  Starts the engine with the observability dashboard and opens the
REM  dashboard in your default browser. Press Ctrl+C in the console to
REM  stop the engine.
REM
REM  The engine folder is located in this order:
REM    1. next to this script
REM    2. the current directory
REM    3. the ENGINE_DIR variable below
REM
REM  Clash and the system proxy are NOT modified. The engine connects
REM  directly.
REM
REM  NOTE: this file must stay ASCII-only. cmd.exe reads batch files in
REM  the system code page, so non-ASCII characters here would be parsed
REM  as commands.
REM ===================================================================

set "ENGINE_DIR=%~dp0"

if not exist "!ENGINE_DIR!engine\cli.py" (
    if exist "%CD%\engine\cli.py" (
        set "ENGINE_DIR=%CD%"
    ) else (
        REM Point this at your clone if you keep the launcher elsewhere.
        set "ENGINE_DIR=C:\path\to\wallet_engine"
    )
)

if not exist "!ENGINE_DIR!engine\cli.py" (
    echo [ERROR] engine not found.
    echo         Looked next to this script and in %CD%.
    echo         Edit ENGINE_DIR in this script to point at the clone.
    pause
    exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -File "!ENGINE_DIR!launch.ps1" -Engine "!ENGINE_DIR!"

endlocal
