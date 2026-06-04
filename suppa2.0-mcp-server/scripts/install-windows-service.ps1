#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Install the Suppa 2.0 MCP server as an always-on Windows service (HTTP transport).

.DESCRIPTION
    Registers the server with NSSM (the Non-Sucking Service Manager) so that it:
      - starts automatically at boot, before any user logs in (runs as LocalSystem),
      - restarts automatically if it crashes,
      - writes stdout/stderr to rotating log files.

    The Suppa API token is NOT stored in the service config - it is read from the
    project's .env file at runtime (NSSM sets the working directory accordingly).

.PARAMETER ProjectDir
    Path to the suppa2.0-mcp-server folder. Defaults to this script's parent folder.

.PARAMETER Python
    Path to the python.exe that has 'suppa_mcp' installed (pip install -e .).
    Defaults to the python found on PATH.

.PARAMETER ServiceName
    Windows service name. Default: SuppaMCP.

.PARAMETER BindHost
    Address to bind the HTTP listener to. Default: 127.0.0.1 (localhost only).
    WARNING: the HTTP endpoint has no authentication - do NOT bind to 0.0.0.0
    unless the port is firewalled or you add an auth proxy in front.

.PARAMETER Port
    TCP port for the HTTP listener. Default: 8000.

.EXAMPLE
    # From an elevated PowerShell:
    .\install-windows-service.ps1 -Python C:\Python314\python.exe
#>
[CmdletBinding()]
param(
    [string]$ProjectDir = (Split-Path -Parent $PSScriptRoot),
    [string]$Python = "",
    [string]$ServiceName = "SuppaMCP",
    [string]$BindHost = "127.0.0.1",
    [int]$Port = 8000
)

$ErrorActionPreference = "Stop"

function Resolve-Python {
    param([string]$Preferred)
    if ($Preferred) {
        if (-not (Test-Path $Preferred)) { throw "Python not found at: $Preferred" }
        return (Resolve-Path $Preferred).Path
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $cmd) { throw "python not found on PATH. Pass -Python C:\path\to\python.exe" }
    return $cmd.Source
}

function Resolve-Nssm {
    $cmd = Get-Command nssm -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }

    Write-Host "NSSM not found. Attempting to install via winget..." -ForegroundColor Yellow
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
        & winget install --id NSSM.NSSM --accept-source-agreements --accept-package-agreements -e | Out-Host
        $cmd = Get-Command nssm -ErrorAction SilentlyContinue
        if ($cmd) { return $cmd.Source }
    }
    throw @"
NSSM is required but could not be installed automatically.
Install it, then re-run this script:
  winget install NSSM.NSSM
  -- or --  choco install nssm
  -- or --  download from https://nssm.cc/download and add nssm.exe to PATH
"@
}

# --- Resolve paths --------------------------------------------------------
$ProjectDir = (Resolve-Path $ProjectDir).Path
$Python = Resolve-Python -Preferred $Python
$Nssm = Resolve-Nssm
$LogDir = Join-Path $ProjectDir "logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

Write-Host "Project : $ProjectDir"
Write-Host "Python  : $Python"
Write-Host "NSSM    : $Nssm"
Write-Host "Service : $ServiceName"
Write-Host "Listen  : http://${BindHost}:$Port/mcp  (health: /health)"

# --- Pre-flight: package import + connectivity ----------------------------
Write-Host "`nVerifying the server can start and reach Suppa..." -ForegroundColor Cyan
Push-Location $ProjectDir
try {
    & $Python -m suppa_mcp --check
    if ($LASTEXITCODE -ne 0) {
        throw "Pre-flight '--check' failed (exit $LASTEXITCODE). Fix SUPPA_API_KEY in .env before installing."
    }
} finally {
    Pop-Location
}

# --- Remove existing service (idempotent) ---------------------------------
$existing = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "`nService '$ServiceName' already exists - removing it first..." -ForegroundColor Yellow
    & $Nssm stop $ServiceName confirm | Out-Null
    Start-Sleep -Seconds 1
    & $Nssm remove $ServiceName confirm | Out-Null
    Start-Sleep -Seconds 1
}

# --- Install ---------------------------------------------------------------
Write-Host "`nInstalling service..." -ForegroundColor Cyan
& $Nssm install $ServiceName $Python "-m" "suppa_mcp"
& $Nssm set $ServiceName AppDirectory $ProjectDir
& $Nssm set $ServiceName AppEnvironmentExtra "SUPPA_MCP_TRANSPORT=http" "SUPPA_MCP_HOST=$BindHost" "SUPPA_MCP_PORT=$Port"
& $Nssm set $ServiceName DisplayName "Suppa 2.0 MCP Server"
& $Nssm set $ServiceName Description "Always-on MCP server for the Suppa platform (HTTP transport)."
& $Nssm set $ServiceName Start SERVICE_AUTO_START

# Auto-restart on crash, with throttling to avoid tight crash loops.
& $Nssm set $ServiceName AppExit Default Restart
& $Nssm set $ServiceName AppRestartDelay 3000
& $Nssm set $ServiceName AppThrottle 5000

# Rotating logs.
& $Nssm set $ServiceName AppStdout (Join-Path $LogDir "service.out.log")
& $Nssm set $ServiceName AppStderr (Join-Path $LogDir "service.err.log")
& $Nssm set $ServiceName AppRotateFiles 1
& $Nssm set $ServiceName AppRotateOnline 1
& $Nssm set $ServiceName AppRotateBytes 1048576

# --- Start & verify --------------------------------------------------------
Write-Host "`nStarting service..." -ForegroundColor Cyan
& $Nssm start $ServiceName

Write-Host "Waiting for the health endpoint..." -ForegroundColor Cyan
$healthy = $false
for ($i = 0; $i -lt 15; $i++) {
    Start-Sleep -Seconds 1
    try {
        $r = Invoke-WebRequest -UseBasicParsing "http://${BindHost}:$Port/health" -TimeoutSec 3
        if ($r.StatusCode -eq 200) { $healthy = $true; break }
    } catch { }
}

if ($healthy) {
    Write-Host "`nOK: '$ServiceName' is running and healthy." -ForegroundColor Green
    Write-Host "  MCP endpoint : http://${BindHost}:$Port/mcp"
    Write-Host "  Health       : http://${BindHost}:$Port/health  (deep: /health?deep=1)"
    Write-Host "  Logs         : $LogDir"
    Write-Host "  Manage       : Get-Service $ServiceName | nssm restart $ServiceName | nssm stop $ServiceName"
} else {
    Write-Warning "Service installed but health check did not pass within 15s."
    Write-Warning "Inspect logs: $LogDir\service.err.log"
    exit 1
}
