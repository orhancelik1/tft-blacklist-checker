@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title PoE2 TFT Overlay

set "VENV_DIR=%~dp0.venv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"
set "VENV_PYW=%VENV_DIR%\Scripts\pythonw.exe"

if not exist "%VENV_PY%" (
    echo [poe2-tft-overlay] First-time setup: creating virtual environment...
    where py >nul 2>&1
    if %errorlevel%==0 (
        py -3.12 -m venv "%VENV_DIR%" 2>nul
        if not exist "%VENV_PY%" py -3 -m venv "%VENV_DIR%"
    ) else (
        python -m venv "%VENV_DIR%"
    )

    if not exist "%VENV_PY%" (
        echo [ERROR] Python 3.10+ not found on PATH.
        pause
        exit /b 1
    )

    echo [poe2-tft-overlay] Installing dependencies ^(CPU-only^)...
    "%VENV_PY%" -m pip install --upgrade pip
    "%VENV_PY%" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] Failed to install dependencies.
        pause
        exit /b 1
    )
)

if "%~1"=="" (
    start "" "%VENV_PYW%" "PoE2 TFT Overlay.pyw"
) else (
    "%VENV_PY%" main.py %*
    if errorlevel 1 pause
)
exit /b 0
