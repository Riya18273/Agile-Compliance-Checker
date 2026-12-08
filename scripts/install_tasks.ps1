<#
Sets up (or removes) the two Windows Task Scheduler tasks, on working days, in this computer's local time:
  ComplianceHelper-Run        12:00  python -m agent.cli run ...      (if the PC was off, it runs when it is next available)
  ComplianceHelper-Heartbeat  14:00  python -m agent.cli heartbeat    (skipped if missed: a missed heartbeat cannot alert anyone)
Both run as the signed-in user, only while that user is signed in, and are a DRY RUN until scripts\apply.flag exists.
Usage: powershell -File scripts\install_tasks.ps1 [-RunTime 12:00] [-HeartbeatTime 14:00] [-Remove]
#>
param(
    [string]$RunTime = "12:00",
    [string]$HeartbeatTime = "14:00",
    [switch]$Remove
)
$ErrorActionPreference = "Stop"
$runName = "ComplianceHelper-Run"
$beatName = "ComplianceHelper-Heartbeat"

if ($Remove) {
    foreach ($n in @($runName, $beatName)) { Unregister-ScheduledTask -TaskName $n -Confirm:$false -ErrorAction SilentlyContinue }
    Write-Output "Removed the two tasks."
    return
}

$script = Join-Path $PSScriptRoot "run_compliance.ps1"
$days = "Monday", "Tuesday", "Wednesday", "Thursday", "Friday"

function Add-ComplianceTask([string]$name, [string]$job, [string]$time, [bool]$catchUp) {
    $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument ("-NoProfile -ExecutionPolicy Bypass -File `"{0}`" -Job {1}" -f $script, $job)
    $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $days -At $time
    $opts = @{ AllowStartIfOnBatteries = $true; DontStopIfGoingOnBatteries = $true; ExecutionTimeLimit = (New-TimeSpan -Minutes 30) }
    if ($catchUp) { $opts["StartWhenAvailable"] = $true }
    $settings = New-ScheduledTaskSettingsSet @opts
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Force `
        -Description ("Compliance helper: {0}. A dry run unless scripts\apply.flag exists." -f $job) | Out-Null
}

Add-ComplianceTask $runName "run" $RunTime $true
Add-ComplianceTask $beatName "heartbeat" $HeartbeatTime $false

Get-ScheduledTask -TaskName $runName, $beatName | ForEach-Object {
    $info = $_ | Get-ScheduledTaskInfo
    "{0}: {1}, next run {2}" -f $_.TaskName, $_.State, $info.NextRunTime
}
if (Test-Path (Join-Path $PSScriptRoot "apply.flag")) { "apply.flag exists: the tasks will really post." } else { "No apply.flag: the tasks are a dry run. Create scripts\apply.flag to switch real posting on." }
