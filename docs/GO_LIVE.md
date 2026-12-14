# Going live: steps for the Windows server

**Nothing in this document has been run on a server.** It is a plan to follow, in order, with the Owner present. The scripts in the `deploy` folder (`install-services.ps1`, `backup.ps1`, `Caddyfile.example`) are written but have never been run. No password or key is written in any of them.

How the pieces fit:

```
Internet --https--> Caddy (ports 80/443) --> waitress (CRM web, 127.0.0.1:8000) --> PostgreSQL
                                             CRM jobs service (run_jobs)   -------> PostgreSQL, MT5 Manager, SMTP
```

## A. What I need from the owner (names only, never send the values in chat)

| # | Value | What it is for | Before launch? |
|---|---|---|---|
| 1 | The Windows server: provider, IP address, an Administrator login for one trusted person | The CRM runs here, always on | Yes |
| 2 | The web address, for example `crm.yourcompany.com`, and access to its DNS | Clients and staff open the CRM there; HTTPS needs it | Yes |
| 3 | Which database: Supabase (a paid plan, not the free one) or PostgreSQL on the server | Keeps all data | Yes |
| 4 | `CRM_DB_URL` or `CRM_DB_NAME/USER/PASSWORD/HOST/PORT` | Connection to that database | Yes |
| 5 | `CRM_SECRET_KEY` | Signs logins and links. Make a new long random one on the server | Yes |
| 6 | `CRM_FIELD_KEY` | Locks clients' bank details. Make it once and keep an offline copy | Yes |
| 7 | `CRM_ALLOWED_HOSTS`, `CRM_CSRF_TRUSTED_ORIGINS`, `CRM_PUBLIC_URL` | The web address, three ways | Yes |
| 8 | `CRM_DEBUG=0` | Switches developer mode off | Yes |
| 9 | A **new** SendGrid API key with the Mail Send permission, and the sender `noreply@stgmarkets.com` (or the whole domain) verified in SendGrid, plus SPF and DKIM records | Sign-up, password and invitation emails. The key used so far was refused by SendGrid | Yes |
| 10 | `MT5_MANAGER_LOGIN`, `MT5_MANAGER_PASSWORD`, `MT5_MANAGER_SERVER`, and the MT5 administrator adding the **new server's IP** to the allowed list | The CRM reads and writes accounts on the live MT5 server | Yes |
| 11 | The Owner's name and email, who sets up 2FA on the first login | The first staff login | Yes |
| 12 | Where backups go (a second disk, another server or cloud storage) and who keeps the offline copy of `.env` | Recovery if the server fails | Yes |
| 13 | New Telegram bot tokens (revoke the old client bot) and a new bridge password | Earlier ones were shown in chat | Yes |
| 14 | The lawyer's final legal texts, IB plans, staff list and roles, blocked countries, the PAMM account and commission | Entered in the admin panel after login. See `STAFF_ROLES_GUIDE.md` | Yes |
| 15 | The old CRM's email template JSON files | Added in Settings > Email templates | No, can follow |
| 16 | `CRM_STAFF_IP_ALLOWLIST` (your office IP addresses) | Only those addresses can open staff pages | No, strongly recommended |

## B. Prepare the server

1. Windows Server 2019 or newer, 4 CPU cores, 8 GB RAM, 100 GB SSD. Install all Windows updates. Allow Remote Desktop only from your own IP addresses.
2. Open only ports **80 and 443** to the internet. Keep 8000 (CRM) and 5432 (database) closed.
3. Install **Python 3.14** (the same version used here), **Git** if you will use it, **NSSM** (nssm.cc), **Caddy** (caddyserver.com) and, if the database is on this server, **PostgreSQL**.
4. Make the folder `C:\crm`, put the CRM files in it (without `db.sqlite3`, `local-import`, `staticfiles`, `.env`).
5. In `C:\crm`: `python -m venv .venv`, then `.venv\Scripts\pip install -r requirements.txt`.
6. Create a normal Windows user for the CRM (not an Administrator) with write access to `C:\crm\media`, `C:\crm\logs` and `C:\crm\.locks`.

## C. The `.env` file (on the server only)

Copy `.env.example` to `.env` and fill it in. These lines at least: `CRM_DEBUG=0`, `CRM_SECRET_KEY`, `CRM_FIELD_KEY`, `CRM_ALLOWED_HOSTS`, `CRM_CSRF_TRUSTED_ORIGINS=https://your-address`, `CRM_PUBLIC_URL=https://your-address`, the `CRM_DB_*` lines, `CRM_SMTP_*`, `CRM_FROM_EMAIL`, `CRM_REPLY_TO_EMAIL`, `MT5_MANAGER_*`, `CRM_MT5_FAKE=0`, and the Telegram tokens. Restrict the file so only the CRM's Windows user and Administrators can read it. Do not copy it into chat, email or git.

## D. Database and first login

1. `.venv\Scripts\python manage.py migrate` (creates the empty tables).
2. `.venv\Scripts\python manage.py createsuperuser` for the Owner (a superuser has every role). The password is typed there, by the Owner.
3. `.venv\Scripts\python manage.py collectstatic --noinput` (copies the CSS and scripts for the live server).
4. Load the group setup (Group mapping) in the admin panel, or run `manage.py import_mt5_groups` (reads MT5), then set the mapping for live and demo groups as before.

## E. Always-on services and HTTPS

1. Copy `deploy\Caddyfile.example` to `C:\caddy\Caddyfile` and put your address in it. Point the address (DNS "A" record) to the server IP.
2. Check the three paths at the top of `deploy\install-services.ps1`, then run it once as Administrator. It makes:
   - **STG-CRM**: the web server (waitress, only on this computer);
   - **STG-CRM-Jobs**: `run_jobs --every 300`, which records partner commissions, releases bonuses, collects copy-trading fees, updates competitions and sends statements and Telegram alerts;
   - **STG-Caddy**: HTTPS. The certificate is made and renewed by itself the first time the address works.
3. Start them: `nssm start STG-CRM`, `nssm start STG-CRM-Jobs`, `nssm start STG-Caddy`. Each is set to start by itself after a reboot.
4. **Copy trading:** add the service `STG-CRM-Copier` (`manage.py run_copier`); without it *Turn copying on* copies nothing. The commands are in the script as a comment. It follows the on/off button.
5. After https works, add `CRM_HSTS_SECONDS=31536000` to `.env` and restart STG-CRM.
6. The development server starts the jobs by itself, but the live server does not. That is why the Jobs service is needed.

## F. Backups

1. Set `$target` in `deploy\backup.ps1` to a disk or share that is not the server's system disk.
2. In Windows Task Scheduler, run the script every night at 02:00 as the CRM's Windows user. It saves the database (`pg_dump`) and the `media` folder, and deletes copies older than 30 days.
3. Also copy the backup folder away from the server (cloud storage or another machine).
4. Keep an **encrypted copy of `.env`**, above all `CRM_FIELD_KEY`, away from the server. Without that key the stored bank details cannot be read again, whatever the backup.
5. **Test a restore once before launch** into an empty database, and open the CRM on it.
6. If the database is Supabase: use a paid plan (free projects can pause when unused), and still run the nightly dump.

## G. Security checks before opening to clients

Run each and fix anything marked FAIL:

1. `.venv\Scripts\python manage.py check_launch` prints OK, WARN or FAIL for developer mode, secret key, field key, allowed host, https address, 2FA, database, tables up to date, a staff login, email, MT5, static files and folders. It never prints a secret.
2. `.venv\Scripts\python manage.py check --deploy`.
3. All staff have 2FA on and unique logins. Roles and limits follow `STAFF_ROLES_GUIDE.md`.
4. Revoke and replace every secret that was ever shown in chat: the SendGrid key, the Telegram client bot token, the bridge password. Old values must not stay valid.
5. In the SendGrid account, check domain authentication (SPF, DKIM) so mail is not marked as spam.
6. Open `https://your-address` in a browser: the padlock shows, `http://` forwards to `https://`, and login works.
7. Take a backup and restore it (item F5).
8. On the MT5 side, check the Manager account has only the rights the CRM needs.

## H. Launch day order

1. Everything in G is green or understood.
2. Owner logs in, sets up 2FA, adds staff, sets blocked countries, IB plans, legal texts, and the PAMM account.
3. **Supervised live test with a small amount** (see the checklist in `LAUNCH_STATUS.md`): sign up, KYC, open a live account, small deposit and withdrawal, one partner trade and commission.
4. **Existing traders:** on *All MT5 accounts > Import into the CRM*, preview, import, then send invitations in batches of 50. Imported clients must accept the terms on first login and get no statements until then.
5. Watch the logs in `C:\crm\logs` and the Telegram staff alerts for the first days.

## I. If something goes wrong

- The site does not open: check the three services (`nssm status STG-CRM`), then `C:\crm\logs\web-error.log`.
- A bad change: stop `STG-CRM` and `STG-CRM-Jobs`, put the previous files back, start them again. The database is not changed by file changes.
- A bad database state: restore the last backup into an empty database, point `.env` at it, restart.
