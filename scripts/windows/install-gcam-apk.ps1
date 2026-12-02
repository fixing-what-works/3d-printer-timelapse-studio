<#
.SYNOPSIS
    Installs or detects a modded GCam APK (with Pro Controls) on the Pixel 7 Pro and wires it into config.yaml.
.DESCRIPTION
    Supports installing a downloaded BSG MGC 9.2/9.3 (ENG package recommended) or BigKaka AGC 9.2 APK via ADB,
    auto-detecting its Android package name & launcher activity, and updating timelapse/daemon/config.yaml.
#>
[CmdletBinding()]
param(
    [string]$ApkPath = "",
    [string]$Serial = "",
    [switch]$DetectOnly,
    [switch]$OpenDownloadPage
)

$ErrorActionPreference = "Stop"

$BsgUrl = "https://www.celsoazevedo.com/files/android/google-camera/dev-bsg/"
$AgcUrl = "https://www.celsoazevedo.com/files/android/google-camera/dev-BigKaka/"

Write-Host "`n=== Pixel 7 Pro — Modded GCam APK Setup (HDR+ + Pro Controls) ===" -ForegroundColor Cyan
Write-Host "Recommended builds on Celso Azevedo:" -ForegroundColor Yellow
Write-Host "  1. BSG MGC 9.2 / 9.3 (ENG variant -> com.google.android.GoogleCameraEng): $BsgUrl"
Write-Host "  2. BigKaka AGC 9.2 (with Pixel 7 Pro .agc config if needed):              $AgcUrl"
Write-Host ""

if ($OpenDownloadPage) {
    Start-Process $BsgUrl
    if (-not $ApkPath -and -not $DetectOnly) {
        Write-Host "Opened BSG GCam page in your browser. Download the *_ENG.apk, then re-run this script." -ForegroundColor Green
        exit 0
    }
}

if (-not (Get-Command adb -ErrorAction SilentlyContinue)) {
    Write-Error "'adb' was not found on PATH. Run setup-pixel-adb.ps1 -InstallDeps first."
    exit 1
}

$adbBase = @()
if ($Serial) {
    $adbBase = @("-s", $Serial)
}

$state = (& adb @adbBase get-state 2>$null | Out-String).Trim()
if ($state -ne "device") {
    Write-Warning "No authorized ADB device detected (state: '$state'). Connect Pixel 7 Pro first."
    exit 1
}

function Find-GCamPackages {
    $raw = (& adb @adbBase shell pm list packages 2>$null | Out-String)
    $pkgs = @()
    foreach ($line in ($raw -split "`r?`n")) {
        $trimmed = $line.Trim()
        if ($trimmed.StartsWith("package:")) {
            $pkg = $trimmed.Substring(8).Trim()
            if ($pkg -and $pkg -ne "com.google.android.GoogleCamera") {
                if ($pkg -match "^com\.google\.android\.GoogleCameraEng$" -or
                    $pkg -match "^com\.android\.MGC" -or
                    $pkg -match "^com\.agc\." -or
                    $pkg -match "^com\.samsung\.agc\." -or
                    $pkg -match "^com\.shamim\." -or
                    $pkg -match "^com\.sgcam\." -or
                    $pkg -match "^com\.hasli\." -or
                    $pkg -match "gcam") {
                    $pkgs += $pkg
                }
            }
        }
    }
    return $pkgs
}

function Resolve-LauncherActivity([string]$PackageName) {
    if (-not $PackageName) { return "" }
    $out = (& adb @adbBase shell cmd package resolve-activity --brief $PackageName 2>$null | Out-String)
    $lines = $out -split "`r?`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ -ne "" }
    for ($i = $lines.Count - 1; $i -ge 0; $i--) {
        if ($lines[$i] -match "^[A-Za-z0-9_.$]+/[A-Za-z0-9_.$]+$") {
            return $lines[$i]
        }
    }
    return ""
}

function Update-DaemonYaml([string]$PackageName, [string]$ActivityName) {
    $repoTimelapse = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
    $configFile = Join-Path $repoTimelapse "daemon\config.yaml"
    $exampleFile = Join-Path $repoTimelapse "daemon\config.example.yaml"
    if (-not (Test-Path $configFile) -and (Test-Path $exampleFile)) {
        Copy-Item $exampleFile $configFile
    }
    if (-not (Test-Path $configFile)) {
        return
    }
    $venvPy = Join-Path $repoTimelapse "daemon\.venv\Scripts\python.exe"
    $pyExe = if (Test-Path $venvPy) { $venvPy } else { "python" }
    $pyCode = @"
import sys, yaml
from pathlib import Path
p = Path(sys.argv[1])
data = yaml.safe_load(p.read_text(encoding='utf-8')) or {}
adb = data.setdefault('adb', {})
adb['camera_app'] = 'gcam_mod'
adb['gcam_package'] = sys.argv[2]
adb['gcam_activity'] = sys.argv[3]
adb['camera_dir'] = '/sdcard/DCIM/Camera'
p.write_text(yaml.safe_dump(data, sort_keys=False), encoding='utf-8')
"@
    & $pyExe -c $pyCode $configFile $PackageName $ActivityName
    if ($LASTEXITCODE -eq 0) {
        Write-Host "Updated $configFile -> camera_app=gcam_mod, gcam_package=$PackageName" -ForegroundColor Green
    }
}

if ($DetectOnly) {
    $found = Find-GCamPackages
    if (-not $found) {
        Write-Warning "No modded GCam APK detected on Pixel. Download BSG MGC ENG or BigKaka AGC and re-run without -DetectOnly."
        exit 1
    }
    $chosen = $found[0]
    $act = Resolve-LauncherActivity $chosen
    Write-Host "Detected GCam package: $chosen" -ForegroundColor Green
    if ($act) { Write-Host "Resolved launcher activity: $act" -ForegroundColor Cyan }
    Update-DaemonYaml $chosen $act
    exit 0
}

if (-not $ApkPath) {
    Add-Type -AssemblyName System.Windows.Forms
    $dlg = New-Object System.Windows.Forms.OpenFileDialog
    $dlg.Title = "Select Downloaded Modded GCam APK"
    $dlg.Filter = "Android APK (*.apk)|*.apk|All files (*.*)|*.*"
    if ($dlg.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) {
        Write-Host "Cancelled." -ForegroundColor Yellow
        exit 0
    }
    $ApkPath = $dlg.FileName
}

if (-not (Test-Path $ApkPath)) {
    Write-Error "APK file not found: $ApkPath"
    exit 1
}

$beforeOut = (& adb @adbBase shell pm list packages 2>$null | Out-String)
$beforeSet = @{}
foreach ($l in ($beforeOut -split "`r?`n")) {
    if ($l.Trim().StartsWith("package:")) {
        $beforeSet[$l.Trim().Substring(8).Trim()] = $true
    }
}

Write-Host "Installing APK via ADB: $ApkPath ..." -ForegroundColor Cyan
& adb @adbBase install -r $ApkPath
if ($LASTEXITCODE -ne 0) {
    Write-Error "adb install failed."
    exit 1
}

$afterOut = (& adb @adbBase shell pm list packages 2>$null | Out-String)
$newPkgs = @()
foreach ($l in ($afterOut -split "`r?`n")) {
    if ($l.Trim().StartsWith("package:")) {
        $p = $l.Trim().Substring(8).Trim()
        if ($p -and -not $beforeSet.ContainsKey($p)) {
            $newPkgs += $p
        }
    }
}

$targetPkg = ""
if ($newPkgs.Count -gt 0) {
    $targetPkg = $newPkgs[0]
} else {
    $detected = Find-GCamPackages
    if ($detected.Count -gt 0) {
        $targetPkg = $detected[0]
    }
}

if (-not $targetPkg) {
    Write-Warning "APK installed, but package name could not be auto-detected. Run with -DetectOnly or set adb.gcam_package in config.yaml."
    exit 0
}

$targetAct = Resolve-LauncherActivity $targetPkg
Write-Host "Installed package: $targetPkg" -ForegroundColor Green
if ($targetAct) {
    Write-Host "Launcher activity: $targetAct" -ForegroundColor Cyan
}

Update-DaemonYaml $targetPkg $targetAct

Write-Host "Launching $targetPkg once so you can grant camera/storage permissions..." -ForegroundColor Cyan
if ($targetAct) {
    & adb @adbBase shell am start -n $targetAct | Out-Null
} else {
    & adb @adbBase shell monkey -p $targetPkg -c android.intent.category.LAUNCHER 1 | Out-Null
}

Write-Host "Done! Next, enable Pro Controls (ISO/Shutter/Focus/WB), set Volume Key -> Shutter, and disable Top Shot / Macro Focus / Auto Night Sight." -ForegroundColor Green
