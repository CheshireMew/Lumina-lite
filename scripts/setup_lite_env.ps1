param(
    [string]$VenvPath = ".venv-lite",
    [string]$CachePath = ".pip-cache",
    [switch]$SkipDevDependencies,
    [switch]$ResolvePathsOnly
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$pathHelpers = Join-Path $PSScriptRoot "lite_env_paths.ps1"
if (!(Test-Path -LiteralPath $pathHelpers -PathType Leaf)) {
    throw "Environment path helper not found: $pathHelpers"
}
. $pathHelpers

$venv = Resolve-WorkspaceOrAbsolutePath -WorkspaceRoot $root -PathValue $VenvPath
$cache = Resolve-WorkspaceOrAbsolutePath -WorkspaceRoot $root -PathValue $CachePath
if ($ResolvePathsOnly) {
    [ordered]@{
        venv_path = $venv
        cache_path = $cache
    } | ConvertTo-Json -Compress
    return
}

$requirements = Join-Path $root "requirements-lite.txt"
$buildRequirements = Join-Path $root "requirements-build.txt"
$devRequirements = Join-Path $root "requirements-dev.txt"

function Invoke-CheckedPython {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Executable,
        [Parameter(Mandatory = $true)]
        [string[]]$Arguments,
        [Parameter(Mandatory = $true)]
        [string]$Description
    )

    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Description failed with exit code $LASTEXITCODE"
    }
}

$requiredFiles = @($requirements, $buildRequirements)
if (!$SkipDevDependencies) {
    $requiredFiles += $devRequirements
}
foreach ($requiredFile in $requiredFiles) {
    if (!(Test-Path -LiteralPath $requiredFile -PathType Leaf)) {
        throw "Requirements file not found: $requiredFile"
    }
}

if (!(Test-Path -LiteralPath $venv -PathType Container)) {
    Invoke-CheckedPython -Executable "python" -Arguments @("-m", "venv", $venv) -Description "Virtual environment creation"
}

New-Item -ItemType Directory -Force -Path $cache | Out-Null
$env:PIP_CACHE_DIR = $cache

$windowsPython = Join-Path $venv "Scripts/python.exe"
$unixPython = Join-Path $venv "bin/python"
if (Test-Path -LiteralPath $windowsPython -PathType Leaf) {
    $python = $windowsPython
} elseif (Test-Path -LiteralPath $unixPython -PathType Leaf) {
    $python = $unixPython
} else {
    throw "Virtual environment Python is missing: $venv"
}

Invoke-CheckedPython -Executable $python -Arguments @("-m", "pip", "install", "--upgrade", "pip") -Description "pip upgrade"
Invoke-CheckedPython -Executable $python -Arguments @("-m", "pip", "install", "-r", $requirements) -Description "Runtime dependency installation"
Invoke-CheckedPython -Executable $python -Arguments @("-m", "pip", "install", "-r", $buildRequirements) -Description "Build dependency installation"
if (!$SkipDevDependencies) {
    Invoke-CheckedPython -Executable $python -Arguments @("-m", "pip", "install", "-r", $devRequirements) -Description "Development dependency installation"
}

Write-Host "Lumina Lite environment is ready: $venv"
