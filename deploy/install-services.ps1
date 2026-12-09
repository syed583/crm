# NOT RUN BY ANYONE YET. Read it, then run it once, as Administrator, on the live Windows server.
# It makes three always-on Windows services with NSSM (https://nssm.cc): the CRM web server, the background jobs, and Caddy (https).
# Adjust the three paths below first. No password or key is written here: the CRM reads them from C:\crm\.env.
$ErrorActionPreference = "Stop"
$app    = "C:\crm"                                   # the CRM folder
$python = "$app\.venv\Scripts"
$caddy  = "C:\caddy\caddy.exe"                       # where caddy.exe was put
$nssm   = "nssm"                                     # nssm.exe must be on the PATH

# 1. The CRM web server (waitress). It listens only on this computer; Caddy is the public door.
& $nssm install STG-CRM "$python\waitress-serve.exe" "--listen=127.0.0.1:8000 --threads=8 --trusted-proxy=127.0.0.1 --trusted-proxy-headers=`"x-forwarded-for x-forwarded-proto x-forwarded-host`" --clear-untrusted-proxy-headers crm.wsgi:application"
& $nssm set STG-CRM AppDirectory $app
& $nssm set STG-CRM Start SERVICE_AUTO_START
& $nssm set STG-CRM AppStdout "$app\logs\web.log"
& $nssm set STG-CRM AppStderr "$app\logs\web-error.log"
& $nssm set STG-CRM AppRotateFiles 1

# 2. The background jobs: partner commissions, bonuses, copy-trading fees, competitions, statements, Telegram alerts.
& $nssm install STG-CRM-Jobs "$python\python.exe" "manage.py run_jobs --every 300"
& $nssm set STG-CRM-Jobs AppDirectory $app
& $nssm set STG-CRM-Jobs Start SERVICE_AUTO_START
& $nssm set STG-CRM-Jobs AppStdout "$app\logs\jobs.log"
& $nssm set STG-CRM-Jobs AppStderr "$app\logs\jobs-error.log"

# 3. Caddy (https). Copy deploy\Caddyfile.example to C:\caddy\Caddyfile and put your address in it first.
& $nssm install STG-Caddy $caddy "run --config C:\caddy\Caddyfile"
& $nssm set STG-Caddy Start SERVICE_AUTO_START

# Copy trading runs its own service. Add it ONLY when the Owner has switched copy trading on:
#   nssm install STG-CRM-Copier "$python\python.exe" "manage.py run_copier --execute"

New-Item -ItemType Directory -Force "$app\logs" | Out-Null
Write-Host "Services made. Start them with: nssm start STG-CRM ; nssm start STG-CRM-Jobs ; nssm start STG-Caddy"
