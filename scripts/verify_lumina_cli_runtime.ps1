param(
    [string]$SourceRoot = $env:LUMINA_CLI_DEV_ROOT
)

$ErrorActionPreference = "Stop"
$expectedVersion = "0.2.0"

if ([string]::IsNullOrWhiteSpace($SourceRoot)) {
    throw "Set LUMINA_CLI_DEV_ROOT to the independent Lumina CLI checkout."
}

$resolvedRoot = [System.IO.Path]::GetFullPath($SourceRoot)
$packageFile = Join-Path $resolvedRoot "packages\cli\package.json"
$entry = Join-Path $resolvedRoot "packages\cli\dist\cli.js"
$agentHost = Join-Path $resolvedRoot "packages\coding-agent\dist\lumina-agent.exe"
if (!(Test-Path -LiteralPath $packageFile -PathType Leaf)) {
    throw "Lumina CLI package metadata not found: $packageFile"
}

$metadata = Get-Content -LiteralPath $packageFile -Raw | ConvertFrom-Json
if ([string]$metadata.version -ne $expectedVersion) {
    throw "Lumina Lite expects Lumina CLI $expectedVersion, got '$($metadata.version)'."
}
if (!(Test-Path -LiteralPath $entry -PathType Leaf)) {
    throw "Lumina CLI is not built: $entry"
}
if (!(Test-Path -LiteralPath $agentHost -PathType Leaf)) {
    throw "Lumina CLI native Agent host is not built: $agentHost"
}

Write-Host "Verified Lumina CLI $expectedVersion: $entry"
Write-Host "Verified native Agent host: $agentHost"
