$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$venvPython = Join-Path $root ".venv-lite/Scripts/python.exe"
$spec = Join-Path $root "lumina_lite/packaging/lumina_lite.spec"
$dist = Join-Path $root "dist_lite"
$work = Join-Path $root "build_lite"
$pyinstallerCache = Join-Path $root ".pyinstaller-cache"
$qtAllowlistPath = Join-Path $root "lumina_lite/packaging/qt_runtime_allowlist.json"
$luminaCliBundleRoot = $env:LUMINA_CLI_BUNDLE_ROOT
$expectedLuminaCliVersion = "0.2.0"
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

if ([string]::IsNullOrWhiteSpace($luminaCliBundleRoot)) {
    throw "Set LUMINA_CLI_BUNDLE_ROOT to the verified Lumina CLI $expectedLuminaCliVersion bundle before packaging Lite."
}
$luminaCliBundleRoot = [IO.Path]::GetFullPath($luminaCliBundleRoot)
$luminaCliBundleExecutable = Join-Path $luminaCliBundleRoot "lumina.exe"
$luminaCliAgentHost = Join-Path $luminaCliBundleRoot "lumina-agent.exe"
$luminaCliSandboxHelper = Join-Path $luminaCliBundleRoot "lumina-sandbox.ps1"
if (!(Test-Path -LiteralPath $luminaCliBundleExecutable -PathType Leaf)) {
    throw "Lumina CLI bundle entry not found: $luminaCliBundleExecutable"
}
if (!(Test-Path -LiteralPath $luminaCliAgentHost -PathType Leaf)) {
    throw "Lumina CLI native Agent host not found: $luminaCliAgentHost"
}
if (!(Test-Path -LiteralPath $luminaCliSandboxHelper -PathType Leaf)) {
    throw "Lumina CLI Windows sandbox helper not found: $luminaCliSandboxHelper"
}
$luminaCliBundleVersion = (& $luminaCliBundleExecutable --version).Trim()
if ($LASTEXITCODE -ne 0 -or $luminaCliBundleVersion -ne $expectedLuminaCliVersion) {
    throw "Lumina CLI bundle version mismatch. Expected $expectedLuminaCliVersion, got '$luminaCliBundleVersion'."
}
$env:LUMINA_CLI_BUNDLE_ROOT = $luminaCliBundleRoot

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

$executable = Join-Path $package "LuminaLite.exe"
if (!(Test-Path -LiteralPath $executable -PathType Leaf)) {
    throw "Packaged executable not found: $executable"
}
$packagedLuminaCli = Join-Path $package "_internal/lumina-cli/lumina.exe"
$packagedLuminaAgent = Join-Path $package "_internal/lumina-cli/lumina-agent.exe"
$packagedLuminaSandbox = Join-Path $package "_internal/lumina-cli/lumina-sandbox.ps1"
if (!(Test-Path -LiteralPath $packagedLuminaCli -PathType Leaf)) {
    throw "Packaged Lumina CLI runtime not found: $packagedLuminaCli"
}
if (!(Test-Path -LiteralPath $packagedLuminaAgent -PathType Leaf)) {
    throw "Packaged Lumina CLI native Agent host not found: $packagedLuminaAgent"
}
if (!(Test-Path -LiteralPath $packagedLuminaSandbox -PathType Leaf)) {
    throw "Packaged Lumina CLI sandbox helper not found: $packagedLuminaSandbox"
}
$packagedLuminaCliVersion = (& $packagedLuminaCli --version).Trim()
if ($LASTEXITCODE -ne 0 -or $packagedLuminaCliVersion -ne $expectedLuminaCliVersion) {
    throw "Packaged Lumina CLI version mismatch. Expected $expectedLuminaCliVersion, got '$packagedLuminaCliVersion'."
}

$smokeRoot = Join-Path $work "packaged-smoke"
$smokeData = Join-Path $smokeRoot "data"
$smokeConfig = Join-Path $smokeRoot "lumina-lite.toml"
New-Item -ItemType Directory -Force -Path $smokeRoot | Out-Null
$smokeDataToml = [IO.Path]::GetFullPath($smokeData).Replace('\', '/').Replace('"', '\"')
$smokeConfigText = @"
[app]
data_dir = "$smokeDataToml"
setup_completed = true

[desktop]
start_avatar_window = false
start_control_window = true

[providers]
tts = "none"
stt = "none"
"@
[IO.File]::WriteAllText($smokeConfig, $smokeConfigText, [Text.UTF8Encoding]::new($false))

$previousQtPlatform = $env:QT_QPA_PLATFORM
$previousSmokeMs = $env:LUMINA_LITE_SMOKE_MS
$previousConfigPath = $env:LUMINA_LITE_CONFIG_PATH
$smoke = $null
try {
    $env:QT_QPA_PLATFORM = "offscreen"
    $env:LUMINA_LITE_SMOKE_MS = "500"
    $env:LUMINA_LITE_CONFIG_PATH = $smokeConfig
    $smoke = Start-Process -FilePath $executable -PassThru -WindowStyle Hidden
    if (!$smoke.WaitForExit(30000)) {
        Stop-Process -Id $smoke.Id -Force
        $null = $smoke.WaitForExit(5000)
        throw "Packaged smoke test did not exit within 30 seconds."
    }
    if ($smoke.ExitCode -ne 0) {
        throw "Packaged smoke test failed with exit code $($smoke.ExitCode)"
    }
} finally {
    if ($null -ne $smoke -and !$smoke.HasExited) {
        Stop-Process -Id $smoke.Id -Force
    }
    $env:QT_QPA_PLATFORM = $previousQtPlatform
    $env:LUMINA_LITE_SMOKE_MS = $previousSmokeMs
    $env:LUMINA_LITE_CONFIG_PATH = $previousConfigPath
}

Write-Host "Lumina Lite package created: $package"
Write-Host "Package size: $packageMegabytes MB ($($packageFiles.Count) files)"
Write-Host "Packaged smoke test passed: $executable"
