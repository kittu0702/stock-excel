# Registers a Windows scheduled task that creates the day's Excel sheet at 4:15 PM, Monday-Friday.
# Runs as you, only while you're signed in; if the PC was off at 4:15 it runs as soon as it's back on.
# Usage:    powershell -ExecutionPolicy Bypass -File .\install-task.ps1
# Remove:   Unregister-ScheduledTask -TaskName "Stock Excel Daily Update" -Confirm:$false
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$pyw = Join-Path $root ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $pyw)) { throw "Run .\run.ps1 once first to set up the Python environment." }

$action = New-ScheduledTaskAction -Execute $pyw -Argument "-m app.daily" -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At "4:15PM"
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30)
Register-ScheduledTask -TaskName "Stock Excel Daily Update" -Action $action -Trigger $trigger -Settings $settings `
    -Description "Creates today's stock Excel sheet in $root\data\sheets" -Force | Out-Null
Write-Host "Scheduled: 'Stock Excel Daily Update' at 4:15 PM, Mon-Fri." -ForegroundColor Green
