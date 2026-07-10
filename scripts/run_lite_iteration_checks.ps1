$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Python = Join-Path $Root ".venv-lite\Scripts\python.exe"
if (-not (Test-Path $Python)) {
  $Python = "python"
}

& $Python scripts\run_lite_iteration_checks.py @args
exit $LASTEXITCODE
