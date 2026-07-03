$ErrorActionPreference = "Stop"
$OutputEncoding = [System.Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$root = $PSScriptRoot
$liteBuild = Join-Path $root "scripts/build_lite.ps1"

if (!(Test-Path $liteBuild)) {
    throw "Lumina Lite build script not found: $liteBuild"
}

Write-Host "Building Lumina Lite native package..." -ForegroundColor Cyan
powershell -NoLogo -NoProfile -ExecutionPolicy Bypass -File $liteBuild
exit $LASTEXITCODE
