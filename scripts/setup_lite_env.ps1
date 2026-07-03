param(
    [string]$VenvPath = ".venv-lite",
    [string]$CachePath = ".pip-cache"
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$venv = Join-Path $root $VenvPath
$cache = Join-Path $root $CachePath
$requirements = Join-Path $root "requirements-lite.txt"

if (!(Test-Path $requirements)) {
    throw "requirements-lite.txt not found: $requirements"
}

if (!(Test-Path $venv)) {
    python -m venv $venv
}

New-Item -ItemType Directory -Force -Path $cache | Out-Null
$env:PIP_CACHE_DIR = $cache

$python = Join-Path $venv "Scripts/python.exe"
& $python -m pip install --upgrade pip
& $python -m pip install -r $requirements

Write-Host "Lumina Lite environment is ready: $venv"
