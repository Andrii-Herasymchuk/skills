#Requires -RunAsAdministrator
<#
.SYNOPSIS
    Stop and remove the Suppa MCP Windows service created by install-windows-service.ps1.

.PARAMETER ServiceName
    Windows service name. Default: SuppaMCP.
#>
[CmdletBinding()]
param(
    [string]$ServiceName = "SuppaMCP"
)

$ErrorActionPreference = "Stop"

function Resolve-Nssm {
    $cmd = Get-Command nssm -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

$svc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if (-not $svc) {
    Write-Host "Service '$ServiceName' is not installed. Nothing to do." -ForegroundColor Yellow
    return
}

$nssm = Resolve-Nssm
if ($nssm) {
    & $nssm stop $ServiceName confirm | Out-Null
    Start-Sleep -Seconds 1
    & $nssm remove $ServiceName confirm | Out-Null
} else {
    # Fallback to sc.exe if NSSM is no longer available.
    Stop-Service -Name $ServiceName -Force -ErrorAction SilentlyContinue
    & sc.exe delete $ServiceName | Out-Null
}

Start-Sleep -Seconds 1
if (Get-Service -Name $ServiceName -ErrorAction SilentlyContinue) {
    Write-Warning "Service '$ServiceName' still present. Reboot may be required to fully remove it."
    exit 1
}
Write-Host "Service '$ServiceName' removed." -ForegroundColor Green
