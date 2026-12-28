# Updates the CRM on the server from GitHub, checks that the site answers, and goes back to the old version by itself if it does not.
# Run it as Administrator, from any folder:   powershell -ExecutionPolicy Bypass -File C:\crm\deploy\update.ps1
# It replaces the usual steps: git pull, collectstatic (only when static files changed), nssm restart.
# What it never does:
#   - it never runs a database migration (a migration needs the owner's OK; the script stops and puts the old version back)
#   - it never touches .env, the database, or uploaded files
#   - it stops before changing anything if someone edited a file on the server by hand
# Plain ASCII on purpose: Windows PowerShell 5.1 reads this file in the old code page.
param(
    [string]$App      = "C:\crm",
    [string]$Service  = "STG-CRM",
    [string]$Repo     = "https://github.com/syed583/crm.git",
    [string]$Branch   = "main",
    [string]$Health   = "http://127.0.0.1:8000/healthz/",
    [string]$Python   = "",
    [int]$WaitSeconds = 90
)
# git and nssm write progress to the error stream; do not let that stop the script. Every command's exit code is checked below.
$ErrorActionPreference = "Continue"
Set-Location $App
if (-not $Python) { $Python = Join-Path $App ".venv\Scripts\python.exe" }

function Say($text) { Write-Host $text }
function Stop-Here($text) { Write-Host ""; Write-Host "STOPPED: $text" -ForegroundColor Red; exit 1 }
function Invoke-Git {
    $out = & git.exe @args 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) { Stop-Here ("git " + ($args -join " ") + " failed:`n" + $out) }
    return $out.Trim()
}
function Restart-Crm {
    try { $null = & nssm restart $Service 2>&1; return ($LASTEXITCODE -eq 0) } catch { return $false }
}
# The CRM only answers to the web addresses in CRM_ALLOWED_HOSTS (first one used here, read from .env and never printed),
# so the check goes to 127.0.0.1 but says it is for that address, the way Caddy does.
function Get-SiteName {
    $name = "127.0.0.1"
    try {
        $line = Get-Content (Join-Path $App ".env") -ErrorAction Stop | Where-Object { $_ -match '^\s*CRM_ALLOWED_HOSTS\s*=' } | Select-Object -First 1
        if ($line) {
            $first = ((($line -split "=", 2)[1]) -split ",")[0].Trim().Trim('"').Trim("'")
            if ($first) { $name = $first }
        }
    } catch { }
    return $name
}
function Get-StatusCode([string]$url, [string]$siteName) {
    try {
        $req = [System.Net.HttpWebRequest]::Create($url)
        $req.Host = $siteName
        $req.Timeout = 8000
        $req.AllowAutoRedirect = $false
        $req.Headers.Add("X-Forwarded-Proto", "https")
        $resp = $req.GetResponse()
        $code = [int]$resp.StatusCode
        $resp.Close()
        return $code
    } catch [System.Net.WebException] {
        if ($_.Exception.Response) { return [int]$_.Exception.Response.StatusCode }
        return 0
    } catch { return 0 }
}
# true once the address answers: 200 for the health address; for the start page of an old version (no health address) any answer below 400
function Test-Alive([string]$url, [bool]$anyAnswer = $false) {
    $siteName = Get-SiteName
    $until = (Get-Date).AddSeconds($WaitSeconds)
    while ((Get-Date) -lt $until) {
        Start-Sleep -Seconds 3
        $code = Get-StatusCode $url $siteName
        if ($code -eq 200) { return $true }
        if ($anyAnswer -and $code -ge 200 -and $code -lt 400) { return $true }
    }
    return $false
}
function Collect-Static {
    try { $null = & $Python (Join-Path $App "manage.py") collectstatic --noinput 2>&1; return ($LASTEXITCODE -eq 0) } catch { return $false }
}

if (-not (Get-Command nssm -ErrorAction SilentlyContinue)) { Stop-Here "nssm was not found. Run this from the server where the STG-CRM service is installed." }
if (-not (Test-Path $Python)) { Stop-Here "the Python of the CRM was not found at $Python" }

# 1. nothing edited by hand on the server
$dirty = Invoke-Git status --porcelain --untracked-files=no
if ($dirty) { Stop-Here "files on the server were changed by hand, so the update did not start:`n$dirty" }

# 2. fetch, and look at what would change before changing it
$before = Invoke-Git rev-parse HEAD
Invoke-Git fetch $Repo $Branch | Out-Null
$target = Invoke-Git rev-parse FETCH_HEAD
if ($before -eq $target) { Say "Already up to date ($($before.Substring(0,8)))."; exit 0 }
$files = (Invoke-Git diff --name-only $before $target) -split "`n" | Where-Object { $_ }
$migrations = @($files | Where-Object { $_ -match "/migrations/\d" })
$staticChanged = @($files | Where-Object { $_ -like "static/*" }).Count -gt 0
if ($migrations.Count -gt 0) {
    Stop-Here ("this update has database changes (migrations):`n  " + ($migrations -join "`n  ") + "`nNothing was changed. Ask the owner for the OK, then update by hand and run migrate.")
}

# 3. take the new version
Invoke-Git merge --ff-only $target | Out-Null
Say ("New version " + $target.Substring(0, 8) + " (was " + $before.Substring(0, 8) + "), " + $files.Count + " files changed.")
$ok = $true
if ($staticChanged) { Say "Static files changed: collectstatic..."; if (-not (Collect-Static)) { $ok = $false; Say "collectstatic failed." } }
if ($ok) { Say "Restarting $Service..."; if (-not (Restart-Crm)) { $ok = $false; Say "The restart failed." } }
if ($ok) { Say "Waiting for the site to answer..."; if (-not (Test-Alive $Health)) { $ok = $false; Say "The site did not answer in $WaitSeconds seconds." } }

if ($ok) {
    Say ""
    Say ("DONE. The site is running " + $target.Substring(0, 8) + ".")
    exit 0
}

# 4. it did not come up: put the old version back
Write-Host ""
Write-Host "Going back to the old version $($before.Substring(0,8))..." -ForegroundColor Yellow
Invoke-Git reset --hard $before | Out-Null
if ($staticChanged) { Collect-Static | Out-Null }
Restart-Crm | Out-Null
$back = Test-Alive ($Health -replace "/healthz/?$", "/") $true        # the old version has no health address; its start page answering is enough
if ($back) { Stop-Here "the update ($($target.Substring(0,8))) did not start, so the old version $($before.Substring(0,8)) was put back and the site answers again. Send this screen to the developer." }
Stop-Here "the update did not start AND the old version does not answer either. Look at the service log (nssm) and call the developer now."
