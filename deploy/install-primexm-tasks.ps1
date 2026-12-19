# Makes the two PrimeXM jobs in Windows Task Scheduler. Run once, as Administrator, on the server (from C:\crm):
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install-primexm-tasks.ps1
# Add -Dry to only print what would be made. Running it again replaces the tasks (nothing is doubled).
#   STG PrimeXM daily    every day at 03:00 Dubai (the PrimeXM day closes at 22:00 UTC = 02:00 Dubai): fetch what is new, rebuild the statement, check it
#   STG PrimeXM weekly   every Monday at 03:30 Dubai: fetch the last 14 days again and replace them (late corrections)
# The tasks run as SYSTEM, so no password is asked or stored. The times are Dubai time, turned into this computer's own time zone here.
param([string]$App = "C:\crm", [switch]$Dry)
$ErrorActionPreference = "Stop"
$dubai = [TimeZoneInfo]::FindSystemTimeZoneById("Arabian Standard Time")
function Get-LocalFromDubai([datetime]$when) {
    [TimeZoneInfo]::ConvertTime([datetime]::SpecifyKind($when, [DateTimeKind]::Unspecified), $dubai, [TimeZoneInfo]::Local)
}
$daily = Get-LocalFromDubai ((Get-Date).Date.AddHours(3))
$monday = (Get-Date).Date
while ($monday.DayOfWeek -ne [DayOfWeek]::Monday) { $monday = $monday.AddDays(1) }
$weekly = Get-LocalFromDubai ($monday.AddHours(3).AddMinutes(30))

$script = Join-Path $App "deploy\primexm-job.ps1"
# the folder the user drops the PrimeXM wallet export (CSV) in once a day, after 02:00 Dubai; the daily job imports it and moves it to inbox\done
$inbox = Join-Path $App "local_reports\primexm\inbox"
if (-not $Dry) { New-Item -ItemType Directory -Force -Path (Join-Path $inbox "done") | Out-Null }
Write-Host "Export inbox: $inbox"
$tasks = @(
    @{ Name = "STG PrimeXM daily";  Kind = "daily";  Trigger = { New-ScheduledTaskTrigger -Daily -At $daily.ToString("HH:mm") };                                                  Local = $daily },
    @{ Name = "STG PrimeXM weekly"; Kind = "weekly"; Trigger = { New-ScheduledTaskTrigger -Weekly -DaysOfWeek $weekly.DayOfWeek -At $weekly.ToString("HH:mm") };                    Local = $weekly }
)
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$set = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 1)
foreach ($t in $tasks) {
    $arg = "-NoProfile -ExecutionPolicy Bypass -File `"$script`" -Kind $($t.Kind)"
    Write-Host ("{0}: powershell.exe {1}   ({2:ddd HH:mm} on this computer)" -f $t.Name, $arg, $t.Local)
    if ($Dry) { continue }
    $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $arg -WorkingDirectory $App
    Register-ScheduledTask -TaskName $t.Name -Action $action -Trigger (& $t.Trigger) -Principal $principal -Settings $set -Force | Out-Null
}
if (-not $Dry) {
    foreach ($t in $tasks) { $i = Get-ScheduledTaskInfo -TaskName $t.Name; Write-Host ("{0}: next run {1}" -f $t.Name, $i.NextRunTime) }
}
