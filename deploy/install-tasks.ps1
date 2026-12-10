# NOT RUN BY ANYONE YET. Read it, then run it once, as Administrator, on the live Windows server, after the Owner says yes.
# It makes two Windows scheduled tasks that start by themselves, also after a restart:
#   STG-CRM-Jobs    runs "manage.py run_jobs" every 5 minutes (partner commissions, bonuses, statements, alerts)
#   STG-CRM-Backup  runs deploy\backup.ps1 every day at 02:00 (database and uploaded files, to a folder OUTSIDE C:\crm)
# No password or key is written here: the CRM reads them from C:\crm\.env. The tasks run as the CRM's own Windows user,
# whose password is typed by the Owner when Windows asks for it.
$ErrorActionPreference = "Stop"
$app  = "C:\crm"
$user = "crmsvc"                                   # the CRM's normal (not Administrator) Windows user

# every 5 minutes, forever; a run that is still busy is not started twice
$jobs = New-ScheduledTaskAction -Execute "$app\.venv\Scripts\python.exe" -Argument "manage.py run_jobs" -WorkingDirectory $app
$every5 = New-ScheduledTaskTrigger -Once -At (Get-Date).Date -RepetitionInterval (New-TimeSpan -Minutes 5)
$set = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 30)
# the CRM user's password, typed in the hidden Windows password window; used to register the tasks, never shown or saved
$cred = Get-Credential -UserName ".\$user" -Message "Password of the CRM user $user"
$pw = $cred.GetNetworkCredential().Password
Register-ScheduledTask -TaskName "STG-CRM-Jobs" -Action $jobs -Trigger $every5 -Settings $set -User $user -RunLevel Limited -Password $pw

# every day at 02:00
$backup = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$app\deploy\backup.ps1`"" -WorkingDirectory $app
$daily = New-ScheduledTaskTrigger -Daily -At 2:00
Register-ScheduledTask -TaskName "STG-CRM-Backup" -Action $backup -Trigger $daily -Settings $set -User $user -RunLevel Limited -Password $pw
Remove-Variable pw, cred

Write-Host "Tasks made. Check them in Task Scheduler: STG-CRM-Jobs and STG-CRM-Backup."
