# Make the two long random keys in C:\crm\.env on the server: CRM_SECRET_KEY and CRM_FIELD_KEY.
# They are written straight into the file and NEVER shown on screen. A key that is already filled in is left alone,
# so running this twice is safe. Run from C:\crm after the virtual environment is made (step 6 of docs\SERVER_SETUP.md).
param([string]$EnvFile = "C:\crm\.env", [string]$Python = "C:\crm\.venv\Scripts\python.exe")
$ErrorActionPreference = "Stop"
$envFile = $EnvFile
$py = $Python
if (-not (Test-Path $envFile)) { throw "C:\crm\.env does not exist yet. Copy deploy\env.production.template to C:\crm\.env first." }
$lines = Get-Content $envFile
$made = @()
for ($i = 0; $i -lt $lines.Count; $i++) {
    if ($lines[$i] -match '^CRM_SECRET_KEY=(<.*>)?$') {
        $lines[$i] = "CRM_SECRET_KEY=" + (& $py -c "import secrets; print(secrets.token_urlsafe(64))"); $made += "CRM_SECRET_KEY"
    } elseif ($lines[$i] -match '^CRM_FIELD_KEY=(<.*>)?$') {
        $lines[$i] = "CRM_FIELD_KEY=" + (& $py -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"); $made += "CRM_FIELD_KEY"
    }
}
[System.IO.File]::WriteAllLines($envFile, [string[]]$lines, (New-Object System.Text.UTF8Encoding $false))   # UTF-8 without a BOM
if ($made) { "Made: $($made -join ', '). They are in C:\crm\.env and were not shown." } else { "Nothing to do: both keys were already filled in." }
"Now copy CRM_FIELD_KEY to an offline place (a USB stick in a safe, or a password manager). Without it, documents cannot be read again."
