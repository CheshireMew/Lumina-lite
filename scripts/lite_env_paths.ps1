function Resolve-WorkspaceOrAbsolutePath {
    param(
        [Parameter(Mandatory = $true)]
        [string]$WorkspaceRoot,
        [Parameter(Mandatory = $true)]
        [string]$PathValue
    )

    if ([string]::IsNullOrWhiteSpace($WorkspaceRoot)) {
        throw "Workspace root must not be empty."
    }
    if ([string]::IsNullOrWhiteSpace($PathValue)) {
        throw "Path value must not be empty."
    }

    $resolvedWorkspace = [IO.Path]::GetFullPath($WorkspaceRoot)
    $pathRoot = [IO.Path]::GetPathRoot($PathValue)
    $usesWindowsPaths = [IO.Path]::DirectorySeparatorChar -eq [char]'\'
    if ($usesWindowsPaths) {
        $isAbsolute = $pathRoot -match '^[A-Za-z]:[\\/]$' -or $pathRoot.StartsWith('\\')
    } else {
        $isAbsolute = $pathRoot -eq '/'
    }
    if ([IO.Path]::IsPathRooted($PathValue) -and !$isAbsolute) {
        throw "Path must be fully qualified or workspace-relative: $PathValue"
    }

    $candidate = if ($isAbsolute) {
        $PathValue
    } else {
        Join-Path $resolvedWorkspace $PathValue
    }
    $resolved = [IO.Path]::GetFullPath($candidate)
    if ([string]::IsNullOrWhiteSpace([IO.Path]::GetPathRoot($resolved))) {
        throw "Resolved path is not absolute: $resolved"
    }
    return $resolved
}
