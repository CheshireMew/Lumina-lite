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
    & $python -m compileall -q lumina_lite scripts tests
    if ($LASTEXITCODE -ne 0) { throw "compileall failed" }
    & $python -m ruff check lumina_lite scripts tests
    if ($LASTEXITCODE -ne 0) { throw "Ruff failed" }
    & $python -m mypy lumina_lite
    if ($LASTEXITCODE -ne 0) { throw "mypy failed" }
} finally {
    Pop-Location
}
