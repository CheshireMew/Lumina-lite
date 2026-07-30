$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$windowsPython = Join-Path $root ".venv-lite/Scripts/python.exe"
$unixPython = Join-Path $root ".venv-lite/bin/python"

if (Test-Path -LiteralPath $windowsPython -PathType Leaf) {
    $python = $windowsPython
} elseif (Test-Path -LiteralPath $unixPython -PathType Leaf) {
    $python = $unixPython
} else {
    throw "Lumina Lite environment is missing. Run scripts/setup_lite_env.ps1 before starting the app."
}

Push-Location $root
try {
    & $python -m lumina_lite.main
    $exitCode = $LASTEXITCODE
} finally {
    Pop-Location
}

exit $exitCode
