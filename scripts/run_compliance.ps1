<#
Runs one scheduled job and writes a short summary to runs\scheduler.log.
It is a DRY RUN unless the file scripts\apply.flag exists: creating that file is the deliberate step that switches real posting on,
and deleting it switches it off again. Web addresses are removed from everything that is logged.
Usage: powershell -File scripts\run_compliance.ps1 -Job run|heartbeat [-Team m5r] [-Board 71] [-Project M5R]
#>
param(
    [Parameter(Mandatory = $true)][ValidateSet("run", "heartbeat")][string]$Job,
    [string]$Team = "m5r",
    [int]$Board = 71,
    [string]$Project = "M5R"
)
$ErrorActionPreference = "Continue"
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo
$apply = Test-Path (Join-Path $PSScriptRoot "apply.flag")
$logDir = Join-Path $repo "runs"
New-Item -ItemType Directory -Force $logDir | Out-Null
$log = Join-Path $logDir "scheduler.log"

if ($Job -eq "run") {
    $argList = @("-m", "agent.cli", "run", "--team", $Team, "--board", "$Board", "--project", $Project)
} else {
    $argList = @("-m", "agent.cli", "heartbeat", "--team", $Team)
}
if ($apply) { $argList += "--apply" }

Add-Content $log ("[{0}] {1} start, apply={2}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Job, $apply)
$out = & python @argList 2>&1
$code = $LASTEXITCODE
$keep = $out | ForEach-Object { "$_" } | Select-String -Pattern '^\*\*Result|^\[(sent|planned|failed|missing|ok|rest)\]|^Report:|Error|Traceback'
foreach ($m in $keep) {
    Add-Content $log ("    " + ($m.Line -replace 'https?://\S+', '<address>'))
}
Add-Content $log ("[{0}] {1} end, exit code {2}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Job, $code)
exit $code
