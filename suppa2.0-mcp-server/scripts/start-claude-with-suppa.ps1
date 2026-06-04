[CmdletBinding()]
param(
    [string]$ProjectDir = (Split-Path -Parent $PSScriptRoot),
    [string]$Python = "",
    [string]$ClaudeExe = ""
)

$ErrorActionPreference = "Stop"

function Resolve-Python {
    param([string]$Preferred)
    if ($Preferred) {
        if (-not (Test-Path $Preferred)) {
            throw "Python not found at: $Preferred"
        }
        return (Resolve-Path $Preferred).Path
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $cmd) {
        throw "python not found on PATH. Pass -Python C:\\path\\to\\python.exe"
    }
    return $cmd.Source
}

function Resolve-ClaudeExe {
    param([string]$Preferred)
    if ($Preferred) {
        if (-not (Test-Path $Preferred)) {
            throw "Claude executable not found at: $Preferred"
        }
        return (Resolve-Path $Preferred).Path
    }

    $candidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\\Claude\\Claude.exe"),
        (Join-Path $env:LOCALAPPDATA "Claude\\Claude.exe")
    )
    foreach ($path in $candidates) {
        if (Test-Path $path) {
            return $path
        }
    }

    $cmd = Get-Command claude -ErrorAction SilentlyContinue
    if ($cmd) {
        return $cmd.Source
    }

    throw "Could not find Claude.exe. Pass -ClaudeExe C:\\path\\to\\Claude.exe"
}

$ProjectDir = (Resolve-Path $ProjectDir).Path
$Python = Resolve-Python -Preferred $Python

Push-Location $ProjectDir
try {
    & $Python -m suppa_mcp --check
    if ($LASTEXITCODE -ne 0) {
        throw "suppa_mcp --check failed (exit $LASTEXITCODE)."
    }
}
finally {
    Pop-Location
}

if (Get-Process -Name "claude" -ErrorAction SilentlyContinue) {
    Write-Host "Claude is already running."
    exit 0
}

$ClaudeExe = Resolve-ClaudeExe -Preferred $ClaudeExe
Start-Process -FilePath $ClaudeExe | Out-Null
Write-Host "Started Claude: $ClaudeExe"
