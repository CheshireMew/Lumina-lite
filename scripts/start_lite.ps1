$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$venvPython = Join-Path $root ".venv-lite/Scripts/python.exe"

if (Test-Path $venvPython) {
    & $venvPython -m lumina_lite.main
    exit $LASTEXITCODE
}

python -m lumina_lite.main
