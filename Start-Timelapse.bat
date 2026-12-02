@echo off
setlocal EnableExtensions
title Voron Pixel Timelapse

set "BASE_DIR=%~dp0"
set "DAEMON_DIR=%BASE_DIR%daemon"
set "VENV_PY=%DAEMON_DIR%\.venv\Scripts\python.exe"
set "SCRIPT_PY=%DAEMON_DIR%\pixel_timelapse.py"
set "CONFIG_FILE=%DAEMON_DIR%\config.yaml"
set "EXAMPLE_CONFIG=%DAEMON_DIR%\config.example.yaml"
set "PID_FILE=%TEMP%\voron-pixel-timelapse.pid"

:: Prevent duplicate instances
if exist "%PID_FILE%" (
    set /p EXISTING_PID=<"%PID_FILE%"
    if defined EXISTING_PID (
        powershell -NoProfile -Command "$p = Get-Process -Id '%EXISTING_PID%' -ErrorAction SilentlyContinue; if ($p -and $p.ProcessName -like 'python*') { exit 0 } else { exit 1 }"
        if not errorlevel 1 (
            echo Voron Pixel Timelapse is already running ^(PID %EXISTING_PID%^).
            echo Double-click Stop-Timelapse.bat to stop it first.
            pause
            exit /b 0
        )
    )
    del /f /q "%PID_FILE%" >nul 2>&1
)

:: Ensure local config.yaml exists
if not exist "%CONFIG_FILE%" (
    echo Creating config.yaml from config.example.yaml...
    copy /y "%EXAMPLE_CONFIG%" "%CONFIG_FILE%" >nul
)

:: Bootstrap Python venv on first launch
if not exist "%VENV_PY%" (
    echo First-time setup: creating Python virtual environment...
    py -3 -m venv "%DAEMON_DIR%\.venv"
    if errorlevel 1 (
        echo ERROR: Failed to create Python virtual environment. Ensure Python 3.10+ is installed.
        pause
        exit /b 1
    )
    echo Installing daemon dependencies...
    "%VENV_PY%" -m pip install --upgrade pip
    "%VENV_PY%" -m pip install -r "%DAEMON_DIR%\requirements.txt"
    if errorlevel 1 (
        echo ERROR: Failed to install dependencies from requirements.txt.
        pause
        exit /b 1
    )
)

:: Warn if adb or ffmpeg are not on PATH yet
where adb >nul 2>&1
if errorlevel 1 (
    echo [WARN] 'adb' was not found on PATH.
    echo        Run scripts\windows\setup-pixel-adb.ps1 -InstallDeps to install adb, scrcpy, and ffmpeg.
    echo.
)

where ffmpeg >nul 2>&1
if errorlevel 1 (
    echo [WARN] 'ffmpeg' was not found on PATH.
    echo        Stills will still be saved, but MP4 assembly needs ffmpeg ^(setup-pixel-adb.ps1 -InstallDeps^).
    echo.
)

echo Starting Voron Pixel Timelapse daemon...
echo Output folder: %USERPROFILE%\Videos\Voron
echo Keep this window open while recording, or double-click Stop-Timelapse.bat to stop cleanly.
echo.

"%VENV_PY%" "%SCRIPT_PY%" --config "%CONFIG_FILE%"
set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo Daemon exited with error code %EXIT_CODE%.
    pause
    exit /b %EXIT_CODE%
)

exit /b 0
