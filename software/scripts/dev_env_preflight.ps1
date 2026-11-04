param(
    [Parameter(Mandatory = $true)][string]$ProjectRoot,
    [Parameter(Mandatory = $true)][string]$ManagedRoot
)

$ErrorActionPreference = 'Stop'

function Assert-UnderProject([string]$Path, [string]$Root) {
    $fullRoot = [IO.Path]::GetFullPath($Root)
    $fullPath = [IO.Path]::GetFullPath($Path)
    $rootPrefix = $fullRoot.TrimEnd([IO.Path]::DirectorySeparatorChar, [IO.Path]::AltDirectorySeparatorChar) + [IO.Path]::DirectorySeparatorChar
    if (-not $fullPath.StartsWith($rootPrefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Managed path escapes project root: $fullPath"
    }
    $relative = $fullPath.Substring($rootPrefix.Length)
    $current = $fullRoot.TrimEnd([IO.Path]::DirectorySeparatorChar, [IO.Path]::AltDirectorySeparatorChar)
    foreach ($part in ($relative -split '[\\/]')) {
        if ([string]::IsNullOrWhiteSpace($part) -or $part -eq '.') { continue }
        $current = Join-Path $current $part
        if (Test-Path -LiteralPath $current) {
            $item = Get-Item -Force -LiteralPath $current
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "Managed path crosses a reparse point: $current"
            }
        }
    }
}

try {
    $resolvedRoot = (Resolve-Path -LiteralPath $ProjectRoot).Path
    $expectedTmp = Join-Path $resolvedRoot 'TMP'
    $managed = [IO.Path]::GetFullPath($ManagedRoot)
    if ($managed -ne [IO.Path]::GetFullPath((Join-Path $expectedTmp 'dev\software'))) {
        throw "Unexpected development root: $managed"
    }

    $directories = @(
        $expectedTmp,
        $managed,
        (Join-Path $managed 'temp'),
        (Join-Path $managed 'cache\python')
    )

    foreach ($directory in $directories) {
        Assert-UnderProject $directory $resolvedRoot
    }
    foreach ($directory in $directories) {
        New-Item -ItemType Directory -Force -Path $directory | Out-Null
        Assert-UnderProject $directory $resolvedRoot
    }
    exit 0
} catch {
    [Console]::Error.WriteLine("[ERROR] Development output path validation failed: $($_.Exception.Message)")
    exit 2
}
