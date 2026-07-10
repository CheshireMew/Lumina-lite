$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Python = Join-Path $Root ".venv-lite\Scripts\python.exe"
if (-not (Test-Path $Python)) {
  $Python = "python"
}

& $Python scripts\continue_lite_iteration.py @args
exit $LASTEXITCODE
