# Server setup, one step at a time (stox50.ai on 212.135.128.51)

Follow the steps in order, inside Remote Desktop on the server, in **PowerShell opened with "Run as Administrator"**.
After each step, compare what you see with **Expected**. If it differs, stop and send the output (never a password) to the chat.

Rules until the Owner says otherwise in writing:
- **Sumsub stays OFF.** **`CRM_DEBUG=0`.**
- **No `migrate` on the real database.**
- **The CRM services and scheduled jobs are not started.**
- **Nothing is committed or pushed from the server.**
- **Passwords and keys are typed on the server only**, never into chat, email or git.

---

## Before you start
- **The code must be on GitHub `main`.** Today `https://github.com/syed583/crm` is empty. The newest work (commit `f321c1f`, plus the deployment files) is only on the development PC. Push it first.
- **Remote Desktop through BPS web RDP:** before the firewall step (step 14), check from which address BPS web RDP connects. If it is not the office address 86.98.53.196, that address must be added too, or web RDP will be refused.

---

## Step 1. Python 3.14
1. Open https://www.python.org/downloads/windows/ in the server's browser, download **Python 3.14.4, Windows installer (64-bit)** into `C:\Users\Administrator\Downloads`.
2. Install it for all users, quietly:
   ```powershell
   Start-Process "$env:USERPROFILE\Downloads\python-3.14.4-amd64.exe" -ArgumentList "/quiet InstallAllUsers=1 PrependPath=1 Include_test=0" -Wait
   ```
3. Close PowerShell, open it again as Administrator, then:
   ```powershell
   python --version
   ```
**Expected:** `Python 3.14.4`

## Step 2. Git
1. Download **64-bit Git for Windows Setup** from https://git-scm.com/download/win and run it with all default choices.
2. Close and reopen PowerShell as Administrator:
   ```powershell
   git --version
   ```
**Expected:** `git version 2.…windows.1`

## Step 3. NSSM (runs the CRM as a Windows service)
1. Download `nssm-2.24.zip` from https://nssm.cc/download, open it, copy `nssm-2.24\win64\nssm.exe` to `C:\Windows\System32`.
2. Check:
   ```powershell
   nssm version
   ```
**Expected:** a line starting `NSSM: The non-sucking service manager 2.24 64-bit`. A help window instead is also fine: close it.

## Step 4. Caddy (HTTPS)
1. Go to https://caddyserver.com/download, choose **Windows amd64**, and download it.
2. Put it in place:
   ```powershell
   New-Item -ItemType Directory -Force C:\caddy, C:\caddy\logs | Out-Null
   Move-Item "$env:USERPROFILE\Downloads\caddy_windows_amd64*.exe" C:\caddy\caddy.exe
   C:\caddy\caddy.exe version
   ```
**Expected:** `v2.…` followed by a long code.

## Step 5. pg_dump (for the nightly backup)
1. From https://www.enterprisedb.com/downloads/postgres-postgresql-downloads, download the **PostgreSQL 17, Windows x86-64** installer.
2. In the installer, tick **only "Command Line Tools"**. Untick Server, pgAdmin and Stack Builder.
3. Add it to the path:
   ```powershell
   [Environment]::SetEnvironmentVariable("Path", $env:Path + ";C:\Program Files\PostgreSQL\17\bin", "Machine")
   ```
4. Close and reopen PowerShell as Administrator:
   ```powershell
   pg_dump --version
   ```
**Expected:** `pg_dump (PostgreSQL) 17.…`

## Step 6. The CRM's Windows user
This user runs the CRM. It is a normal user, not an Administrator. Windows asks for its password, which you type yourself:
```powershell
$pw = Read-Host -AsSecureString "New password for crmsvc (type it, it is not shown)"
New-LocalUser -Name crmsvc -Password $pw -PasswordNeverExpires -UserMayNotChangePassword -Description "Runs the STG CRM"
```
**Expected:** a small table with `crmsvc  True  Runs the STG CRM`. Keep this password in your password manager.

## Step 7. Get the code into C:\crm (main branch only)
```powershell
git clone --branch main --single-branch https://github.com/syed583/crm.git C:\crm
cd C:\crm
git log --oneline -1
```
**Expected:** the last line shows the newest commit pushed from the development PC (`f321c1f` or later). If you see `warning: You appear to have cloned an empty repository`, the code is not pushed yet: stop.

## Step 8. Folders and permissions
```powershell
New-Item -ItemType Directory -Force C:\crm\media, C:\crm\logs, C:\crm\.locks | Out-Null
icacls C:\crm /grant "crmsvc:(OI)(CI)RX" | Out-Null
foreach ($d in "media", "logs", ".locks") { icacls "C:\crm\$d" /grant "crmsvc:(OI)(CI)M" | Out-Null }
"done"
```
**Expected:** `done`

## Step 9. Virtual environment and packages (the exact tested versions)
```powershell
cd C:\crm
python -m venv .venv
.venv\Scripts\python -m pip install --upgrade pip
.venv\Scripts\pip install -r requirements-server.txt
.venv\Scripts\python -c "import django, waitress, psycopg, qrcode; print('Django', django.get_version(), '- packages OK')"
```
**Expected:** the install ends with `Successfully installed …`, and the last line is `Django 6.1.4 - packages OK`.

## Step 10. The .env file (placeholders, then you type the values)
1. Copy the template, then let the script make the two long random keys. It writes them into the file and never shows them:
   ```powershell
   cd C:\crm
   Copy-Item deploy\env.production.template .env
   powershell -ExecutionPolicy Bypass -File deploy\make-keys.ps1
   ```
   **Expected:** `Made: CRM_SECRET_KEY, CRM_FIELD_KEY. They are in C:\crm\.env and were not shown.`
2. Open it with `notepad C:\crm\.env`. Replace every `<TYPE-…>` with the real value and save. You type these:

   | Line | What to type |
   |---|---|
   | `CRM_DB_URL` | Database user, password, host and name (Supabase "Session pooler" link) |
   | `MT5_MANAGER_SERVER`, `_LOGIN`, `_PASSWORD` | The MT5 Manager account |
   | `CRM_SMTP_PASSWORD` | A **new** SendGrid key with Mail Send permission |
   | `SUMSUB_APP_TOKEN`, `SUMSUB_SECRET_KEY`, `SUMSUB_LEVEL_NAME` | **Production** Sumsub token and its secret (not sandbox). Optional now; the switch stays OFF |

3. Copy `CRM_FIELD_KEY` from the file to an **offline place** (password manager or a USB stick in a safe). Without it, bank details and uploaded documents can never be read again.
4. Lock the file so only Administrators, the system and the CRM user can read it:
   ```powershell
   icacls C:\crm\.env /inheritance:r /grant:r "Administrators:F" "SYSTEM:F" "crmsvc:R" | Out-Null
   Select-String -Path C:\crm\.env -Pattern "<TYPE-|<MADE-" | ForEach-Object { "still to fill: " + ($_.Line -split "=")[0] }
   "check finished"
   ```
**Expected:** only `check finished`. A `still to fill:` line names a value you have not typed yet.

## Step 11. CRM checks (read-only; nothing is written to the database)
```powershell
cd C:\crm
.venv\Scripts\python manage.py check --deploy
.venv\Scripts\python manage.py collectstatic --noinput
.venv\Scripts\python manage.py check_launch
.venv\Scripts\python manage.py showmigrations --plan | Select-String "\[ \]" | Measure-Object | ForEach-Object { "migrations waiting: " + $_.Count }
```
**Expected:**
- **`check --deploy`:** `System check identified 1 issue (0 silenced)`. The one issue is `security.W004` about `SECURE_HSTS_SECONDS`, which is fine until step 15.
- **`collectstatic`:** `… static files copied to 'C:\crm\staticfiles'`.
- **`check_launch`:** a list of OK, WARN and FAIL lines, ending with a count.
  - The only FAIL allowed now is `The database tables are up to date -> run: python manage.py migrate`, because `migrate` has not run. A "database answers" FAIL next to it comes from the same missing tables.
  - Any other FAIL (keys, address, https, email, MT5): stop and send that line.
- **Migrations:** `migrations waiting:` followed by a number. They are only counted here and **not** applied.

## Step 12. Caddy configuration for stox50.ai (not started yet)
```powershell
Copy-Item C:\crm\deploy\Caddyfile.stox50 C:\caddy\Caddyfile
C:\caddy\caddy.exe validate --config C:\caddy\Caddyfile
```
**Expected:** the last line says `Valid configuration`.

What it does:
- `http://` is sent to `https://`, and `www.stox50.ai` to `stox50.ai`.
- HSTS is on for a year.
- `/media/` is never served directly.
- The CRM is only reachable through Caddy.

## Step 13. DNS at Cloudflare (the domain's DNS provider)
In Cloudflare, open stox50.ai, then **DNS → Records**. **Delete** the existing `A` and `AAAA` records for `stox50.ai` and `www`. Today the address points to Cloudflare and shows a 404 page. Then add:

| Type | Name | Content | Proxy status | TTL |
|---|---|---|---|---|
| A | `@` (stox50.ai) | `212.135.128.51` | **DNS only** (grey cloud) | Auto |
| A | `www` | `212.135.128.51` | **DNS only** (grey cloud) | Auto |
| CAA | `@` | `0 issue "letsencrypt.org"` | DNS only | Auto |
| CAA | `@` | `0 issue "sectigo.com"` | DNS only | Auto |

- **Why "DNS only":**
  - Caddy gets its certificate directly.
  - The CRM sees each visitor's real address. Login protection and the staff IP allow list depend on it.
- **The CAA lines** allow only the two authorities Caddy uses to issue certificates for stox50.ai.
- **No AAAA (IPv6) record:** the server has no IPv6 set up.
- **Email records** (SPF, DKIM) are only needed if mail will be sent **from** an `@stox50.ai` address. Today the sender is `noreply@stgmarkets.com`.

Check, after a few minutes:
```powershell
Resolve-DnsName stox50.ai -Server 1.1.1.1 | Select-Object -ExpandProperty IPAddress
```
**Expected:** `212.135.128.51`

## Step 14. Firewall (needs the Owner's yes)
1. **Preview:**
   ```powershell
   powershell -ExecutionPolicy Bypass -File C:\crm\deploy\firewall-lockdown.ps1
   ```
   It lists what would close. It keeps 80 and 443 for everyone and 42020 for the office only.
2. **Apply:** only after yes, run the same command with `-Apply` added.
3. **Undo:** from the BPS VNC console:
   ```powershell
   netsh advfirewall import "C:\firewall-backup\before-lockdown.wfw"
   ```

## Step 15. Go live (each part only after the Owner's written OK)
1. Backup of the real database: `deploy\backup.ps1`, or a Supabase backup.
2. `migrate`, the written OK is required:
   ```powershell
   .venv\Scripts\python manage.py migrate
   ```
3. `createsuperuser` for the Owner (the Owner types the password).
4. Services:
   - Run `deploy\install-services.ps1`.
   - In `services.msc`, set **STG-CRM** to log on as `.\crmsvc`.
   - Start STG-CRM and STG-Caddy: `nssm start STG-CRM` and `nssm start STG-Caddy`.
5. Scheduled jobs and the nightly backup: `deploy\install-tasks.ps1`, after the backup disk (`deploy\add-backup-disk.ps1`).
6. Open `https://stox50.ai`.
   - **Expected:** the padlock shows, `http://` jumps to `https://`, and the login page loads.
   - Then set `CRM_HSTS_SECONDS=31536000` in `.env` and restart STG-CRM.
7. Owner logs in, sets up 2FA, then a supervised small live test (see `docs/LAUNCH_STATUS.md`).
