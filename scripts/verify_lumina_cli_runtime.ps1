param(
    [string]$BundleRoot = $env:LUMINA_CLI_BUNDLE_ROOT
)

$ErrorActionPreference = "Stop"
$expectedVersion = "0.2.0"

if ([string]::IsNullOrWhiteSpace($BundleRoot)) {
    throw "Set LUMINA_CLI_BUNDLE_ROOT to the Lumina CLI $expectedVersion runtime bundle."
}

$resolvedRoot = [System.IO.Path]::GetFullPath($BundleRoot)
if (!(Test-Path -LiteralPath $resolvedRoot -PathType Container)) {
    throw "Lumina CLI bundle directory not found: $resolvedRoot"
}

$requiredFiles = @(
    "lumina.exe",
    "lumina-agent.exe",
    "lumina-sandbox.ps1"
)
foreach ($fileName in $requiredFiles) {
    $filePath = Join-Path $resolvedRoot $fileName
    if (!(Test-Path -LiteralPath $filePath -PathType Leaf)) {
        throw "Lumina CLI bundle file not found: $filePath"
    }
}

$entry = Join-Path $resolvedRoot "lumina.exe"
$versionOutput = & $entry --version
$versionExitCode = $LASTEXITCODE
$actualVersion = ($versionOutput | Out-String).Trim()
if ($versionExitCode -ne 0 -or $actualVersion -ne $expectedVersion) {
    throw "Lumina CLI bundle version mismatch. Expected $expectedVersion, got '$actualVersion'."
}

Write-Host "Verified Lumina CLI ${expectedVersion}: $resolvedRoot"
