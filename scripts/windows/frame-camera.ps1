<#
.SYNOPSIS
    Opens a screen-off scrcpy window to frame the Pixel 7 Pro and lock camera settings.
#>
[CmdletBinding()]
param(
    [string]$Serial = "",
    [string]$CameraApp = "gcam_mod",
    [string]$Package = "",
    [switch]$SkipStartApp
)

$ErrorActionPreference = "Stop"

if (-not (Get-Command scrcpy -ErrorAction SilentlyContinue)) {
    Write-Error "'scrcpy' was not found on PATH. Run setup-pixel-adb.ps1 -InstallDeps first."
    exit 1
}

$targetPkg = $Package.Trim()
if (-not $targetPkg) {
    switch ($CameraApp.Trim().ToLower()) {
        "pixel_camera" { $targetPkg = "com.google.android.GoogleCamera" }
        "open_camera"  { $targetPkg = "net.sourceforge.opencamera" }
        default        { $targetPkg = "com.google.android.GoogleCameraEng" }
    }
}

$alreadyFocused = $false
if (-not $SkipStartApp -and $targetPkg -and (Get-Command adb -ErrorAction SilentlyContinue)) {
    $adbArgs = @()
    if ($Serial) { $adbArgs += @("-s", $Serial) }
    $adbArgs += @("shell", "dumpsys", "window")
    $winOut = (& adb @adbArgs 2>$null | Out-String)
    if ($LASTEXITCODE -eq 0 -and $winOut) {
        $escapedPkg = [regex]::Escape($targetPkg)
        if ($winOut -match "(?:mCurrentFocus|mFocusedApp)=[^\r\n]*?$escapedPkg/") {
            $alreadyFocused = $true
        }
    }
}

$argsList = @(
    "--turn-screen-off",
    "--stay-awake",
    "--window-title",
    "Pixel 7 Pro - Voron Framing ($CameraApp)"
)
if ($SkipStartApp -or $alreadyFocused) {
    Write-Host "$targetPkg is already in the foreground — mirroring without relaunching (preserves locked Pro Controls)." -ForegroundColor Green
} elseif ($targetPkg) {
    $argsList += "--start-app=$targetPkg"
    Write-Host "Launching scrcpy with OLED screen off (--turn-screen-off --stay-awake) -> $targetPkg ..." -ForegroundColor Cyan
}

if ($Serial) {
    $argsList = @("--serial", $Serial) + $argsList
}

switch ($CameraApp.Trim().ToLower()) {
    "open_camera" {
        Write-Host "Tip: Enable Camera2 API, lock MF / ISO / Shutter / WB, and map Volume Up -> Take Photo." -ForegroundColor Yellow
    }
    "pixel_camera" {
        Write-Host "Tip: Set Volume Key -> Shutter, turn OFF Top Shot / Macro Focus / Auto Night Sight / Ultra HDR, and long-press build plate to lock AE/AF." -ForegroundColor Yellow
    }
    default {
        Write-Host "Tip (GCam Mod): Enable Pro Controls -> lock Manual Focus, ISO, Shutter, WB; set Volume Key -> Shutter; turn OFF Top Shot / Macro Focus / Auto Night Sight / Ultra HDR." -ForegroundColor Yellow
    }
}

& scrcpy @argsList
