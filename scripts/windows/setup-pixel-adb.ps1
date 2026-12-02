<#
.SYNOPSIS
    Prepares Windows & Pixel 7 Pro for automated Voron 2.4 timelapses.
.DESCRIPTION
    Optionally installs Google Platform Tools (adb), scrcpy, and FFmpeg via winget,
    ensures %USERPROFILE%\Videos\Voron exists, verifies USB ADB authorization,
    enables Stay Awake while plugged in, and optionally enables Wi-Fi ADB (:5555).
#>
[CmdletBinding()]
param(
    [switch]$InstallDeps,
    [switch]$EnableWifiAdb
)

$ErrorActionPreference = "Stop"

$OutputDir = Join-Path $env:USERPROFILE "Videos\Voron"
if (-not (Test-Path $OutputDir)) {
    New-Item -ItemType Directory -Path $OutputDir -Force | Out-Null
    Write-Host "Created timelapse output directory: $OutputDir" -ForegroundColor Green
} else {
    Write-Host "Timelapse output directory ready: $OutputDir" -ForegroundColor Cyan
}

if ($InstallDeps) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw "winget was not found. Install App Installer from Microsoft Store or install adb, scrcpy, and ffmpeg manually."
    }
    $packages = @(
        @{ Id = "Google.PlatformTools"; Cmd = "adb" },
        @{ Id = "Genymobile.scrcpy"; Cmd = "scrcpy" },
        @{ Id = "Gyan.FFmpeg"; Cmd = "ffmpeg" }
    )
    foreach ($pkg in $packages) {
        if (-not (Get-Command $pkg.Cmd -ErrorAction SilentlyContinue)) {
            Write-Host "Installing $($pkg.Id) via winget..." -ForegroundColor Yellow
            winget install --id $pkg.Id --exact --accept-source-agreements --accept-package-agreements
        } else {
            Write-Host "$($pkg.Cmd) is already installed." -ForegroundColor Green
        }
    }
    $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
    Write-Host "If any newly installed tool isn't recognized yet, open a new terminal so PATH refreshes." -ForegroundColor Cyan
}

if (-not (Get-Command adb -ErrorAction SilentlyContinue)) {
    Write-Warning "'adb' is not on PATH yet. Re-run with -InstallDeps or add Android Platform Tools to PATH."
    exit 1
}

Write-Host "`nChecking connected ADB devices..." -ForegroundColor Cyan
& adb devices

$state = (& adb get-state 2>$null | Out-String).Trim()
if ($state -ne "device") {
    Write-Warning "No authorized ADB device detected (state: '$state'). Unlock the Pixel 7 Pro, enable USB debugging, and accept the RSA prompt."
    exit 1
}

Write-Host "Configuring Stay Awake while plugged in (stay_on_while_plugged_in = 7)..." -ForegroundColor Cyan
& adb shell settings put global stay_on_while_plugged_in 7

if ($EnableWifiAdb) {
    Write-Host "Enabling Wi-Fi ADB on TCP port 5555..." -ForegroundColor Cyan
    & adb tcpip 5555
    $ipRoute = (& adb shell ip route | Out-String)
    if ($ipRoute -match "src\s+(\d+\.\d+\.\d+\.\d+)") {
        $phoneIp = $Matches[1]
        Write-Host "Pixel IP detected: $phoneIp (connect via: adb connect ${phoneIp}:5555)" -ForegroundColor Green
    } else {
        Write-Host "Run 'adb connect <PHONE_IP>:5555' after unplugging USB if using Wi-Fi ADB." -ForegroundColor Yellow
    }
}

Write-Host "`nPixel 7 Pro ADB setup complete." -ForegroundColor Green
