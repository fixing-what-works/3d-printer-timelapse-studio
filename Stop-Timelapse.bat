@echo off
setlocal EnableExtensions
title Stop Voron Pixel Timelapse

set "PID_FILE=%TEMP%\voron-pixel-timelapse.pid"
set "STOP_FILE=%TEMP%\voron-pixel-timelapse.stop"
set "TARGET_PID="

if exist "%PID_FILE%" (
    set /p TARGET_PID=<"%PID_FILE%"
)

:: Validate PID from file, or fall back to process command-line lookup
if defined TARGET_PID (
    powershell -NoProfile -Command "$p = Get-Process -Id '%TARGET_PID%' -ErrorAction SilentlyContinue; if ($p -and $p.ProcessName -like 'python*') { exit 0 } else { exit 1 }"
    if errorlevel 1 (
        set "TARGET_PID="
    )
)

if not defined TARGET_PID (
    for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*pixel_timelapse.py*' } | Select-Object -First 1).ProcessId"`) do (
        set "TARGET_PID=%%P"
    )
)

if not defined TARGET_PID (
    if exist "%PID_FILE%" del /f /q "%PID_FILE%" >nul 2>&1
    if exist "%STOP_FILE%" del /f /q "%STOP_FILE%" >nul 2>&1
    echo Voron Pixel Timelapse is not running.
    timeout /t 2 /nobreak >nul
    exit /b 0
)

echo Stopping Voron Pixel Timelapse ^(PID %TARGET_PID%^)...
type nul > "%STOP_FILE%"

:: Wait up to 6 seconds for graceful shutdown (resets Klipper ENABLED=0)
set "STOPPED=0"
for /l %%I in (1,1,12) do (
    powershell -NoProfile -Command "Start-Sleep -Milliseconds 500; if (Get-Process -Id '%TARGET_PID%' -ErrorAction SilentlyContinue) { exit 1 } else { exit 0 }"
    if not errorlevel 1 (
        set "STOPPED=1"
        goto :done_wait
    )
)

:done_wait
if "%STOPPED%"=="0" (
    echo Daemon did not exit in time; terminating PID %TARGET_PID%...
    taskkill /PID %TARGET_PID% /T /F >nul 2>&1
)

if exist "%PID_FILE%" del /f /q "%PID_FILE%" >nul 2>&1
if exist "%STOP_FILE%" del /f /q "%STOP_FILE%" >nul 2>&1

echo Voron Pixel Timelapse stopped.
timeout /t 2 /nobreak >nul
exit /b 0
