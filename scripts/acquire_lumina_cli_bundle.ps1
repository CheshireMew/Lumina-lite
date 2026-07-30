param(
    [Parameter(Mandatory = $true)]
    [string]$ArchiveUrl,

    [Parameter(Mandatory = $true)]
    [string]$ExpectedSha256,

    [string]$DestinationRoot
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$resolvedProjectRoot = [IO.Path]::GetFullPath($root).TrimEnd(
    [IO.Path]::DirectorySeparatorChar
)
if ([string]::IsNullOrWhiteSpace($DestinationRoot)) {
    $DestinationRoot = Join-Path $root ".lumina-cli-runtime\bundle"
}
$resolvedDestination = [IO.Path]::GetFullPath($DestinationRoot)
if (!$resolvedDestination.StartsWith(
    $resolvedProjectRoot + [IO.Path]::DirectorySeparatorChar,
    [StringComparison]::OrdinalIgnoreCase
)) {
    throw "Lumina CLI bundle destination must stay inside the Lumina Lite workspace: $resolvedDestination"
}
if (Test-Path -LiteralPath $resolvedDestination) {
    throw "Lumina CLI bundle destination already exists: $resolvedDestination"
}

$normalizedUrl = $ArchiveUrl.Trim()
if (!$normalizedUrl.StartsWith("https://", [StringComparison]::OrdinalIgnoreCase)) {
    throw "Lumina CLI bundle URL must use HTTPS."
}
$normalizedSha256 = $ExpectedSha256.Trim().ToUpperInvariant()
if ($normalizedSha256 -notmatch "^[A-F0-9]{64}$") {
    throw "Lumina CLI bundle SHA-256 must contain exactly 64 hexadecimal characters."
}

$downloadRoot = Join-Path (
    Join-Path $root ".lumina-cli-runtime"
) ("download-" + [Guid]::NewGuid().ToString("N"))
$archivePath = Join-Path $downloadRoot "lumina-cli.zip"
$expandedRoot = Join-Path $downloadRoot "expanded"
New-Item -ItemType Directory -Path $downloadRoot | Out-Null

Invoke-WebRequest -Uri $normalizedUrl -OutFile $archivePath
$actualSha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $archivePath).Hash
if ($actualSha256 -ne $normalizedSha256) {
    throw "Lumina CLI bundle SHA-256 mismatch. Expected $normalizedSha256, got $actualSha256."
}

Expand-Archive -LiteralPath $archivePath -DestinationPath $expandedRoot
$verifier = Join-Path $PSScriptRoot "verify_lumina_cli_runtime.ps1"
& $verifier -BundleRoot $expandedRoot

$destinationParent = Split-Path -Parent $resolvedDestination
New-Item -ItemType Directory -Force -Path $destinationParent | Out-Null
Move-Item -LiteralPath $expandedRoot -Destination $resolvedDestination
& $verifier -BundleRoot $resolvedDestination

Write-Output $resolvedDestination
