param(
    [switch]$Dev
)

$ErrorActionPreference = "Stop"
$OutputEncoding = [System.Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$root = $PSScriptRoot
$liteStart = Join-Path $root "scripts/start_lite.ps1"

if (!(Test-Path $liteStart)) {
    throw "Lumina Lite startup script not found: $liteStart"
}

if ($Dev) {
    Write-Host "Lumina Lite uses the native desktop runtime for development and normal startup." -ForegroundColor Yellow
}

powershell -NoLogo -NoProfile -ExecutionPolicy Bypass -File $liteStart
exit $LASTEXITCODE
