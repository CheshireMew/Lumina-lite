$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$venvPython = Join-Path $root ".venv-lite/Scripts/python.exe"
$spec = Join-Path $root "lumina_lite/packaging/lumina_lite.spec"
$dist = Join-Path $root "dist_lite"
$work = Join-Path $root "build_lite"
$pyinstallerCache = Join-Path $root ".pyinstaller-cache"
$qtAllowlistPath = Join-Path $root "lumina_lite/packaging/qt_runtime_allowlist.json"
$resolvedRoot = [IO.Path]::GetFullPath($root).TrimEnd([IO.Path]::DirectorySeparatorChar)

if (!(Test-Path $venvPython)) {
    powershell -ExecutionPolicy Bypass -File (Join-Path $root "scripts/setup_lite_env.ps1")
}

$existingOutputs = @($dist, $work, $pyinstallerCache) | Where-Object { Test-Path -LiteralPath $_ }
if ($existingOutputs.Count -gt 0) {
    $timestamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $archiveRoot = Join-Path $root "archive/builds/$timestamp"
    New-Item -ItemType Directory -Force -Path $archiveRoot | Out-Null
    foreach ($outputPath in $existingOutputs) {
        $resolvedOutput = [IO.Path]::GetFullPath($outputPath)
        if (!$resolvedOutput.StartsWith($resolvedRoot + [IO.Path]::DirectorySeparatorChar)) {
            throw "Refusing to archive build output outside workspace: $resolvedOutput"
        }
        Move-Item -LiteralPath $resolvedOutput -Destination $archiveRoot
    }
    Write-Host "Previous build outputs archived: $archiveRoot"
}

New-Item -ItemType Directory -Force -Path $pyinstallerCache | Out-Null
$env:PYINSTALLER_CONFIG_DIR = $pyinstallerCache

& $venvPython -m PyInstaller --noconfirm --distpath $dist --workpath $work $spec
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE"
}

$package = Join-Path $dist "LuminaLite"
$packageFiles = @(Get-ChildItem -LiteralPath $package -Recurse -File)
$packageBytes = ($packageFiles | Measure-Object -Property Length -Sum).Sum
$packageMegabytes = [math]::Round($packageBytes / 1MB, 2)

if (!(Test-Path -LiteralPath $qtAllowlistPath -PathType Leaf)) {
    throw "Qt runtime allowlist not found: $qtAllowlistPath"
}
$qtAllowlist = Get-Content -Raw -LiteralPath $qtAllowlistPath | ConvertFrom-Json
$allowedQtModules = @($qtAllowlist.module_files | ForEach-Object { $_.ToLowerInvariant() })
$allowedQtPlugins = @($qtAllowlist.plugin_files | ForEach-Object { $_.Replace('\', '/').ToLowerInvariant() })
if (($allowedQtModules | Select-Object -Unique).Count -ne $allowedQtModules.Count) {
    throw "Qt runtime allowlist contains duplicate module files."
}
if (($allowedQtPlugins | Select-Object -Unique).Count -ne $allowedQtPlugins.Count) {
    throw "Qt runtime allowlist contains duplicate plugin files."
}

$qtRoot = Join-Path $package "_internal/PySide6"
$actualQtModules = @(
    Get-ChildItem -LiteralPath $qtRoot -File |
        Where-Object { $_.Name -match '^Qt6.*\.dll$' -or $_.Name -match '^Qt.*\.pyd$' } |
        ForEach-Object { $_.Name.ToLowerInvariant() }
)
$qtPluginRoot = Join-Path $qtRoot "plugins"
$resolvedQtPluginRoot = [IO.Path]::GetFullPath($qtPluginRoot).TrimEnd([IO.Path]::DirectorySeparatorChar)
$actualQtPlugins = @(
    Get-ChildItem -LiteralPath $qtPluginRoot -Recurse -File |
        ForEach-Object {
            $_.FullName.Substring($resolvedQtPluginRoot.Length + 1).Replace('\', '/').ToLowerInvariant()
        }
)

$unexpectedQtModules = @($actualQtModules | Where-Object { $allowedQtModules -notcontains $_ })
$missingQtModules = @($allowedQtModules | Where-Object { $actualQtModules -notcontains $_ })
$unexpectedQtPlugins = @($actualQtPlugins | Where-Object { $allowedQtPlugins -notcontains $_ })
$missingQtPlugins = @($allowedQtPlugins | Where-Object { $actualQtPlugins -notcontains $_ })
if ($unexpectedQtModules.Count -gt 0 -or $missingQtModules.Count -gt 0) {
    throw "Qt module boundary mismatch. Unexpected: $($unexpectedQtModules -join ', '); missing: $($missingQtModules -join ', ')"
}
if ($unexpectedQtPlugins.Count -gt 0 -or $missingQtPlugins.Count -gt 0) {
    throw "Qt plugin boundary mismatch. Unexpected: $($unexpectedQtPlugins -join ', '); missing: $($missingQtPlugins -join ', ')"
}

Write-Host "Lumina Lite package created: $package"
Write-Host "Package size: $packageMegabytes MB ($($packageFiles.Count) files)"
