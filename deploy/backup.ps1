# NOT RUN BY ANYONE YET. A nightly backup of the CRM: the database and the uploaded files.
# Put it in Windows Task Scheduler: every day at 02:00, run as the CRM's Windows user.
# Needs the PostgreSQL command-line tools (pg_dump) on the PATH. It reads the database lines from C:\crm\.env at run time;
# nothing secret is written in this file, in the log, or in the backup folder name.
$ErrorActionPreference = "Stop"
$app    = "C:\crm"
$target = "D:\crm-backups"          # OUTSIDE C:\crm. Best on another disk; if the server has only C:, use C:\crm-backups and copy it off the server
$keep   = 30                        # days to keep

$stamp = Get-Date -Format "yyyy-MM-dd_HHmm"
New-Item -ItemType Directory -Force "$target\$stamp" | Out-Null

# read the CRM_DB_* lines (never printed)
$env_ = @{}
Get-Content "$app\.env" | ForEach-Object { if ($_ -match '^(CRM_DB_[A-Z]+)=(.*)$') { $env_[$Matches[1]] = $Matches[2].Trim('"') } }

if ($env_["CRM_DB_URL"]) {
    & pg_dump --dbname="$($env_['CRM_DB_URL'])" --format=custom --no-owner --file="$target\$stamp\database.dump"
} else {
    $env:PGPASSWORD = $env_["CRM_DB_PASSWORD"]
    & pg_dump --host=$env_["CRM_DB_HOST"] --port=$env_["CRM_DB_PORT"] --username=$env_["CRM_DB_USER"] --dbname=$env_["CRM_DB_NAME"] --format=custom --no-owner --file="$target\$stamp\database.dump"
    Remove-Item Env:PGPASSWORD
}
if ($LASTEXITCODE -ne 0) { throw "pg_dump failed" }

# the uploaded KYC documents and pictures
Copy-Item "$app\media" "$target\$stamp\media" -Recurse -ErrorAction SilentlyContinue

# delete backups older than $keep days
Get-ChildItem $target -Directory | Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-$keep) } | Remove-Item -Recurse -Force
Write-Host "Backup done: $stamp"
# NOT in this backup on purpose: the .env file. Keep an encrypted copy of it, above all CRM_FIELD_KEY, in a safe place away from the server.
