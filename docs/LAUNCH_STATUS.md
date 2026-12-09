# STG Markets CRM: launch status

Last updated after the Supabase migration, the local import, the email setup and the go-live preparation. See `GO_LIVE.md` for the server steps and `STAFF_ROLES_GUIDE.md` for roles.

## Set later from the admin panel (not needed from the owner now)
- **PAMM account** and its **profit commission %**: the Owner adds them under *PAMM* (connect an existing MT5 account, name the manager, set the commission on profit).
- Social (copy) trading commission is set per strategy under *Copy trading*.

## Status by part

| Part | Status | Detail |
|---|---|---|
| MT5 connection | Working | Test mode is off. The admin reads all 357 accounts from the live MT5 Manager (login, name, group, balance, equity, credit, country, last login, linked client). Summary and Live P/L use the same server. |
| Symbol mapping | Working | 245 MT5 groups; mapping set for 4 live and 1 demo group and 7 product types. *Symbols by group* reads the live symbol list. |
| Client setup | Working | Sign-up, KYC with face check, accounts, deposits, withdrawals, wallet, offers, support, Telegram. |
| PostgreSQL (Supabase) | **Done: migrate OK, import OK** | All tables created. The group setup was copied and the import run into it: 47 clients created, 58 MT5 accounts linked, no passwords, no invitations. The real `db.sqlite3` was not changed. |
| User data import | Built and run on Supabase | Matches MT5 accounts to clients by email. 299 accounts left out: 284 have no email, 10 are in groups not mapped, 4 left out on purpose (the owner's test logins), 1 non-client account. Imported clients accept the terms on first login and get no statements until then. |
| Email | **Set up, login refused** | SendGrid settings are in `.env`. The server refused the key (535). A new key with the Mail Send permission is needed. Replies go to the service address. |
| Email templates | Built, waiting for files | *Settings > Email templates* reads the old CRM's JSON files (or `manage.py import_email_templates`), keeps names and text, and previews them. Nothing sends by itself. The JSON files have not been received. |
| IB setup | Built, not configured | Multi-level IB, plans, rebates, spread options, payouts, partner dashboard, and the application questions. No IB plan exists yet: the Owner creates them. |
| Staff | Not entered | Owner, roles and limits are added in *Team & access* after the first login (`STAFF_ROLES_GUIDE.md`). |
| Go-live tools | Ready | `manage.py check_launch` (green/red list, no secrets), `GO_LIVE.md`, and the `deploy` folder (services, HTTPS, nightly backup). Never run on a server. |
| Automatic checks | Passing | See the last test result in the work report. The tests always use a throw-away SQLite database, never the database in `.env`. |

## Blocked: needs the server or the owner
1. **Server, domain, HTTPS, always-on services, scheduled jobs, backups**: need the Windows server and the web address. Steps are in `GO_LIVE.md`.
2. **Email**: needs a new SendGrid key and a verified sender or domain.
3. **Existing traders**: 284 MT5 accounts have no email, so they cannot be matched. Add the email in MT5 or let them sign up.
4. **Old email templates**: need the JSON files.
5. **Legal texts**: need a lawyer's check and the last bracketed parts.
6. **IB plans, staff, blocked countries, PAMM account**: entered by the Owner on the live system.
7. **A supervised test with a small amount of real money** (checklist below).
8. **Secrets shown earlier in chat** (the SendGrid key, the Telegram client bot token, the bridge password) must be replaced.

## Not built, optional (from the IB document)
Bulk partner invitations, XLSX statements and API for partners, forced 2FA for partners, four-eyes payout approval, non-USD currencies. Not needed to launch.

## Live test checklist (owner, with a small amount)
1. Log in as Owner, set up 2FA, add one staff person.
2. Sign up a new test client by email. Check the email arrives.
3. Upload KYC, approve it in the KYC queue.
4. Open a live account. Check it appears in MT5 with the right group.
5. Deposit a small amount, approve, check the MT5 balance. Withdraw it back.
6. Create an IB plan, approve a test partner, register a client through their link, trade a small lot, check the commission and pay it out.
