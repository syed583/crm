# Deployment plan for the Windows server

> The exact commands, one step at a time with the expected output, are in **`docs/SERVER_SETUP.md`** (domain stox50.ai). This page is the overview.

**Nothing here has been run.** Each step changes the server only after the Owner says yes to that step. Passwords and keys are typed on the server by the Owner, never into chat, git or code.

Rules that hold until the Owner changes them: **Sumsub stays OFF**, **`CRM_DEBUG=0`**, **no migrations on the real database**, nothing is committed or pushed from the server.

## How the server is reached
- The server answers only on **Remote Desktop, port 42020**. SSH (22), remote PowerShell (5985/5986), web (80/443) are closed today.
- So every step is done by the Owner inside Remote Desktop, pasting the commands below. The results are copied back to the chat (they contain no secrets).

## Step 0. Check the server (read-only)
Paste `deploy/server_check.ps1` into PowerShell on the server. It reports Windows version, CPU cores (need 4+), RAM (need 8 GB+), free disk and disk type (need 100 GB+ SSD), power and sleep settings, Windows Update, which tools are installed, the firewall and open ports. It changes nothing.

## Step 1. Software (needs OK)
1. **Python 3.14** (the same version as development) from python.org, "Install for all users", "Add to PATH".
2. **Git for Windows**, only to download the code.
3. **NSSM** (nssm.cc), copy `nssm.exe` to `C:\Windows\System32`.
4. **Caddy** (caddyserver.com), put `caddy.exe` in `C:\caddy`.
5. **PostgreSQL command-line tools** (`pg_dump`), needed by the nightly backup.

## Step 2. A Windows user for the CRM (needs OK)
A normal user (not Administrator), for example `crmsvc`, with write access only to `C:\crm\media`, `C:\crm\logs`, `C:\crm\.locks` and the backup folder. The Owner types its password.

## Step 3. The code from GitHub, main branch (needs OK)
Repository: `https://github.com/syed583/crm.git`
```
git clone --branch main --single-branch https://github.com/syed583/crm.git C:\crm
```
- Read-only on the server: no commits, no pushes.
- **Today the repository is empty** (no `main` branch yet). The code, including the newest work (commit `f321c1f`), is only on the development PC. The Owner pushes it to `main` first.
- The repository is **public** (the Owner's decision). The server downloads it without a key. Never put `.env`, databases, uploads or backups in it; `.gitignore` already keeps them out.
- The history was checked before pushing: no keys, tokens or real passwords in any commit; `.env`, databases, uploads and backups are not in git.

## Step 4. Virtual environment and packages (needs OK)
```
cd C:\crm
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

## Step 5. The `.env` file on the server (the Owner fills it in)
Copy `.env.example` to `C:\crm\.env`. At least: `CRM_DEBUG=0`, a new long `CRM_SECRET_KEY`, a new `CRM_FIELD_KEY` (keep an offline copy: it also unlocks the uploaded documents), `CRM_ALLOWED_HOSTS`, `CRM_CSRF_TRUSTED_ORIGINS`, `CRM_PUBLIC_URL` (the web address), the `CRM_DB_*` lines, `CRM_SMTP_*`, `MT5_MANAGER_*`, `CRM_MT5_FAKE=0`. Sumsub lines may be filled, but the switch stays OFF. Only the CRM user and Administrators may read the file.

## Step 6. Checks without touching the database (needs OK)
```
.venv\Scripts\python manage.py check --deploy
.venv\Scripts\python manage.py check_launch
.venv\Scripts\python manage.py collectstatic --noinput
```
`migrate` is **not** run until the Owner says so (after a backup of the real database).

## Step 7. Always-on services (needs OK)
Run `deploy\install-services.ps1` as Administrator. It makes:
- **STG-CRM**: the web server (waitress), only on `127.0.0.1:8000`, starts on boot;
- **STG-Caddy**: HTTPS in front of it, starts on boot.

## Step 8. Scheduled jobs and backup (needs OK)
Run `deploy\install-tasks.ps1` as Administrator. It makes:
- **STG-CRM-Jobs**: `run_jobs` every 5 minutes;
- **STG-CRM-Backup**: `deploy\backup.ps1` every day at 02:00, into **`D:\crm-backups`** (outside `C:\crm`; if the server has only drive C:, `C:\crm-backups`, and copy it off the server too).

## Step 9. HTTPS and the web address (needs the domain)
1. Point the web address (DNS "A" record) to the server.
2. Copy `deploy\Caddyfile.example` to `C:\caddy\Caddyfile` and put the address in it.
3. Open ports **80 and 443** in Windows Firewall and at the hosting provider. Keep 8000 closed.
4. Restrict Remote Desktop (port 42020) to the Owner's own IP addresses.

## Step 10. Outside services
- MT5 administrator: allow the server's IP for the Manager API.
- Sumsub: add the server's IP to the App Token whitelist (switch stays OFF).
- SendGrid: new key with Mail Send, verified sender.

## Step 11. Before opening to clients (needs OK each)
Backup of the real database, then `migrate`; `encrypt_uploads --apply` for older uploads; first Owner login with 2FA; a supervised small live test (see `LAUNCH_STATUS.md`).
