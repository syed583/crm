# NOT RUN BY ANYONE YET. Read it, then run it once, as Administrator, on the live Windows server.
# It makes two always-on Windows services with NSSM (https://nssm.cc): the CRM web server and Caddy (https). Jobs and backups: install-tasks.ps1.
# Adjust the three paths below first. No password or key is written here: the CRM reads them from C:\crm\.env.
$ErrorActionPreference = "Stop"
$app    = "C:\crm"                                   # the CRM folder
$python = "$app\.venv\Scripts"
$caddy  = "C:\caddy\caddy.exe"                       # where caddy.exe was put
$nssm   = "nssm"                                     # nssm.exe must be on the PATH

# 1. The CRM web server (waitress). It listens only on this computer; Caddy is the public door.
& $nssm install STG-CRM "$python\waitress-serve.exe"
# The start line is written straight into the service settings: passed through "nssm install", the quotes around the
# list of proxy headers get lost, waitress then reads them as separate words, prints its help and stops (SERVICE_PAUSED).
Set-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Services\STG-CRM\Parameters" -Name AppParameters -Value '--listen=127.0.0.1:8000 --threads=8 --trusted-proxy=127.0.0.1 --trusted-proxy-headers="x-forwarded-for x-forwarded-proto x-forwarded-host" --clear-untrusted-proxy-headers crm.wsgi:application'
& $nssm set STG-CRM AppDirectory $app
& $nssm set STG-CRM Start SERVICE_AUTO_START
& $nssm set STG-CRM AppStdout "$app\logs\web.log"
& $nssm set STG-CRM AppStderr "$app\logs\web-error.log"
& $nssm set STG-CRM AppRotateFiles 1
# run the CRM as its own normal Windows user (the password is asked in a hidden window, never written down)
$c = Get-Credential -UserName ".\crmsvc" -Message "Password of the CRM user crmsvc"
& $nssm set STG-CRM ObjectName ".\crmsvc" $c.GetNetworkCredential().Password
Remove-Variable c

# 2. The background jobs (run_jobs every 5 minutes) and the daily backup are Windows scheduled tasks: see deploy\install-tasks.ps1.
#    Do not also make a jobs service here, or the jobs would run twice.

# 3. Caddy (https). Copy deploy\Caddyfile.example to C:\caddy\Caddyfile and put your address in it first.
& $nssm install STG-Caddy $caddy "run --config C:\caddy\Caddyfile"
& $nssm set STG-Caddy Start SERVICE_AUTO_START

# Copy trading runs its own service (without it, "Turn copying on" copies nothing). Add it when the Owner wants copy trading:
#   nssm install STG-CRM-Copier "$python\python.exe" "manage.py run_copier"
#   nssm set STG-CRM-Copier AppDirectory $app
#   then "nssm edit STG-CRM-Copier": on the Log on tab give it the same Windows user as STG-CRM.

New-Item -ItemType Directory -Force "$app\logs" | Out-Null
Write-Host "Services made. Start them with: nssm start STG-CRM ; nssm start STG-Caddy"
