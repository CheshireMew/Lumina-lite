$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$WindowsPython = Join-Path $Root ".venv-lite\Scripts\python.exe"
$UnixPython = Join-Path $Root ".venv-lite/bin/python"
if (Test-Path -LiteralPath $WindowsPython -PathType Leaf) {
  $Python = $WindowsPython
} elseif (Test-Path -LiteralPath $UnixPython -PathType Leaf) {
  $Python = $UnixPython
} else {
  throw "Lumina Lite environment is missing. Run scripts/setup_lite_env.ps1 before running iteration checks."
}

& $Python scripts\run_lite_iteration_checks.py @args
exit $LASTEXITCODE
