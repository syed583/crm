# Runs one PrimeXM job and keeps its output in C:\crm\logs\primexm.log (also the error text when it fails; the exit code is 1 then, so Task Scheduler shows the failure).
#   powershell -NoProfile -ExecutionPolicy Bypass -File C:\crm\deploy\primexm-job.ps1 -Kind daily
# Read only at PrimeXM. No password or key is read, printed or written here: the settings stay in C:\crm\.env and the reader takes them from there.
param([ValidateSet("daily", "weekly")][string]$Kind = "daily")
$app = Split-Path -Parent $PSScriptRoot
$logs = Join-Path $app "logs"
New-Item -ItemType Directory -Force -Path $logs | Out-Null
$log = Join-Path $logs "primexm.log"
Set-Location $app
"=== $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') PrimeXM $Kind job started" | Out-File -FilePath $log -Append -Encoding utf8
& "$app\.venv\Scripts\python.exe" manage.py primexm_sync --kind $Kind 2>&1 | Out-File -FilePath $log -Append -Encoding utf8
$code = $LASTEXITCODE
"=== $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') finished with exit code $code" | Out-File -FilePath $log -Append -Encoding utf8
exit $code
