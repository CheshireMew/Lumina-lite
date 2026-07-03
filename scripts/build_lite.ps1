$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$venvPython = Join-Path $root ".venv-lite/Scripts/python.exe"
$spec = Join-Path $root "lumina_lite/packaging/lumina_lite.spec"
$dist = Join-Path $root "dist_lite"
$work = Join-Path $root "build_lite"
$pyinstallerCache = Join-Path $root ".pyinstaller-cache"

if (!(Test-Path $venvPython)) {
    powershell -ExecutionPolicy Bypass -File (Join-Path $root "scripts/setup_lite_env.ps1")
}

New-Item -ItemType Directory -Force -Path $pyinstallerCache | Out-Null
$env:PYINSTALLER_CONFIG_DIR = $pyinstallerCache

& $venvPython -m PyInstaller --noconfirm --clean --distpath $dist --workpath $work $spec
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE"
}

Write-Host "Lumina Lite package created: $dist/LuminaLite"
