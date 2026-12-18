@echo off
setlocal EnableExtensions
title 3D Printer Timelapse Studio

set "BASE_DIR=%~dp0"
set "DAEMON_DIR=%BASE_DIR%daemon"
set "VENV_DIR=%DAEMON_DIR%\.venv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"
set "VENV_PYW=%VENV_DIR%\Scripts\pythonw.exe"
set "APP_PY=%BASE_DIR%app\timelapse_app.py"
set "CONFIG_FILE=%DAEMON_DIR%\config.yaml"
set "EXAMPLE_CONFIG=%DAEMON_DIR%\config.example.yaml"

if not exist "%CONFIG_FILE%" (
    copy /y "%EXAMPLE_CONFIG%" "%CONFIG_FILE%" >nul
)

if not exist "%VENV_PYW%" goto :create_venv

"%VENV_PY%" -m pip --version >nul 2>&1
if not errorlevel 1 goto :check_deps

echo Repairing virtual environment pip...
"%VENV_PY%" -m ensurepip --upgrade >nul 2>&1
"%VENV_PY%" -m pip --version >nul 2>&1
if not errorlevel 1 goto :check_deps

echo Rebuilding incomplete Python virtual environment...
rmdir /s /q "%VENV_DIR%" >nul 2>&1

:create_venv
echo First-time setup: creating Python virtual environment...
py -3 -m venv "%VENV_DIR%"
if errorlevel 1 (
    echo ERROR: Failed to create Python virtual environment.
    pause
    exit /b 1
)
"%VENV_PY%" -m pip --version >nul 2>&1
if errorlevel 1 (
    "%VENV_PY%" -m ensurepip --upgrade
)

:check_deps
"%VENV_PY%" -c "import customtkinter, PIL, yaml, aiohttp, websockets" >nul 2>&1
if errorlevel 1 (
    echo Installing missing desktop UI dependencies...
    "%VENV_PY%" -m pip install -r "%DAEMON_DIR%\requirements.txt"
    if errorlevel 1 (
        echo ERROR: Failed to install dependencies.
        pause
        exit /b 1
    )
)

start "" "%VENV_PYW%" "%APP_PY%" --config "%CONFIG_FILE%"
exit /b 0
