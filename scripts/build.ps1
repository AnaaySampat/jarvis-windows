# Build the JARVIS Windows installer (NSIS) with bundled Python backend.
# Prerequisites: Python 3.11+, Node.js 20+, Rust, WebView2 runtime, and Visual Studio
# Build Tools with the C++ tools AND a Windows SDK (without the SDK, Rust stops with
# "linker `link.exe` not found").
# Usage: .\scripts\build.ps1

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Gui  = Join-Path $Root "jarvis-studio-gui"

Write-Host "JARVIS release build" -ForegroundColor Cyan

& (Join-Path $Root "scripts\package-backend.ps1")

Push-Location $Gui
try {
    if (-not (Test-Path "node_modules")) {
        npm ci
    }
    npm run tauri:build
    # npm's failure is only an exit code; without this the script went on to list
    # installers left from earlier builds as if this one had made them.
    if ($LASTEXITCODE -ne 0) { throw "The Tauri build failed (exit $LASTEXITCODE)." }
} finally {
    Pop-Location
}

$Bundle = Join-Path $Gui "src-tauri\target\release\bundle\nsis"
$Version = (Get-Content (Join-Path $Gui "src-tauri\tauri.conf.json") -Raw | ConvertFrom-Json).version
$Installer = Get-ChildItem $Bundle -Filter "*_${Version}_x64-setup.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $Installer) { throw "No $Version installer in $Bundle. Check the cargo/tauri build log above." }
Write-Host "`nInstaller output:" -ForegroundColor Green
Write-Host "  $($Installer.FullName)  ($($Installer.LastWriteTime))"

Write-Host "`nThe NSIS installer includes JARVIS.exe and the frozen jarvis-backend folder."
Write-Host "Users only need API keys at first launch - no Python install required."
