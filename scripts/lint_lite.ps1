$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$windowsPython = Join-Path $root ".venv-lite/Scripts/python.exe"
$unixPython = Join-Path $root ".venv-lite/bin/python"

if (Test-Path -LiteralPath $windowsPython) {
    $python = $windowsPython
} elseif (Test-Path -LiteralPath $unixPython) {
    $python = $unixPython
} else {
    throw "Lite virtual environment is missing. Run scripts/setup_lite_env.ps1 first."
}

Push-Location $root
try {
    & $python -m lumina_lite.tooling.quality_gate
    if ($LASTEXITCODE -ne 0) {
        throw "Lumina Lite quality gate failed with exit code $LASTEXITCODE"
    }
} finally {
    Pop-Location
}
