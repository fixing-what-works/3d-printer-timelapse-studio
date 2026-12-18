@echo off
setlocal EnableExtensions
title Update 3D Printer Timelapse Studio

set "BASE_DIR=%~dp0"
set "RELEASE_URL=https://github.com/fixing-what-works/3d-printer-timelapse-studio/releases"

if not exist "%BASE_DIR%.git" (
    echo [INFO] This folder was not installed with "git clone".
    echo.
    echo To update a ZIP download:
    echo   1. Download the latest release from:
    echo      %RELEASE_URL%
    echo   2. Or clone once with Git so Update-Studio.bat can pull updates automatically:
    echo      git clone https://github.com/fixing-what-works/3d-printer-timelapse-studio.git
    echo.
    echo Your local daemon\config.yaml and presets\profiles.json are ignored by Git and will be kept safe.
    pause
    exit /b 1
)

where git >nul 2>&1
if errorlevel 1 (
    echo ERROR: "git" was not found on PATH.
    echo Install Git for Windows or download the latest release from:
    echo   %RELEASE_URL%
    pause
    exit /b 1
)

echo Checking for updates from origin...
git -C "%BASE_DIR%" pull --ff-only
if errorlevel 1 (
    echo.
    echo ERROR: Could not fast-forward pull ^(you may have local uncommitted edits^).
    echo Check "git status" or download the latest release from:
    echo   %RELEASE_URL%
    pause
    exit /b 1
)

echo.
echo Updated cleanly! Your daemon\config.yaml and presets\profiles.json were preserved.
echo Any new Python dependencies will install automatically when you launch 3D-Printer-Timelapse-Studio.bat.
pause
exit /b 0
