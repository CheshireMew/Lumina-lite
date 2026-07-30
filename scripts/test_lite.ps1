$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$windowsPython = Join-Path $root ".venv-lite/Scripts/python.exe"
$unixPython = Join-Path $root ".venv-lite/bin/python"

if (Test-Path -LiteralPath $windowsPython -PathType Leaf) {
    $python = $windowsPython
} elseif (Test-Path -LiteralPath $unixPython -PathType Leaf) {
    $python = $unixPython
} else {
    throw "Lumina Lite environment is missing. Run scripts/setup_lite_env.ps1 before running tests."
}

Push-Location $root
try {
    & $python -m pytest tests/test_lumina_lite_runtime.py -q
    if ($LASTEXITCODE -ne 0) {
        throw "Lumina Lite tests failed with exit code $LASTEXITCODE"
    }
} finally {
    Pop-Location
}
