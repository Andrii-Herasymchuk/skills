[CmdletBinding()]
param(
    [string]$TaskName = "SuppaClaudeStartup",
    [string]$ProjectDir = (Split-Path -Parent $PSScriptRoot),
    [string]$Python = "",
    [string]$ClaudeExe = ""
)

$ErrorActionPreference = "Stop"

$ProjectDir = (Resolve-Path $ProjectDir).Path
$BootstrapScript = Join-Path $ProjectDir "scripts\\start-claude-with-suppa.ps1"
if (-not (Test-Path $BootstrapScript)) {
    throw "Missing script: $BootstrapScript"
}

$argParts = @(
    "-NoProfile",
    "-ExecutionPolicy", "Bypass",
    "-File", "`"$BootstrapScript`"",
    "-ProjectDir", "`"$ProjectDir`""
)
if ($Python) {
    $argParts += @("-Python", "`"$Python`"")
}
if ($ClaudeExe) {
    $argParts += @("-ClaudeExe", "`"$ClaudeExe`"")
}

$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument ($argParts -join " ")
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Description "Start Claude with Suppa MCP preflight check at login" -Force | Out-Null

Write-Host "Installed startup task '$TaskName'."
Write-Host "Run now: Start-ScheduledTask -TaskName $TaskName"
