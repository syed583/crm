# STG Markets CRM: launch status (checked 9 Dec 2026)

Checked against the real MT5 server (read only) and the real database. No data was changed.

## Set later from the admin panel (not needed from the owner now)
- **PAMM account** and its **profit commission %**: the Owner adds them later under *PAMM* in the admin menu (connect an existing MT5 account, name the manager, set the commission on profit). There are no PAMM funds in the real database yet.
- Social (copy) trading commission is set per strategy under *Copy trading*, the same way.

## Status by part

| Part | Status | Detail |
|---|---|---|
| MT5 connection | Working | Test mode is off (`CRM_MT5_FAKE=0`). The admin read 357 accounts from the live MT5 Manager in 6 seconds. |
| Admin shows MT5 data | Working | *All MT5 accounts* shows, for every account: login, name, group, balance, equity, credit, leverage, country, last login, registration date, and whether it is linked to a CRM client. Name and group come back for all 357; email for 62. *Summary & P/L* and *Live P/L* read the same server. |
| Symbol mapping | Working | 245 MT5 groups imported. *Group mapping* is set for the groups clients can open (4 live, 1 demo, 7 product types). *Symbols by group* reads the live symbol list: group `real\B\Pre\STG` returned 31 symbols (27 forex, 2 gold, 2 silver). |
| Client setup | Working, nearly empty | Sign-up, KYC with face check, account opening, deposits, withdrawals, wallet, offers, support, Telegram. Real data: 1 client, 4 accounts, 8 transactions. |
| User data import | **Built, not run on live** | *All MT5 accounts > Import into the CRM* (Owner only) matches MT5 accounts to CRM clients by email, creates the clients that do not exist, links their real MT5 accounts, and then sends invitation emails (choose a password) in batches of 50. It only reads MT5. A preview on the real data (nothing written): 47 new clients and 58 accounts could be imported. **284 of the 357 MT5 accounts have no email** and cannot be matched; 10 sit in groups not set up in Group mapping. |
| IB setup | Built, not configured | Multi-level IB, plans, rebates, spread options, payouts and the partner dashboard are built and tested. The real database has 0 IB plans and 0 spread options, so no partner can be activated until the Owner creates a plan. One IB application exists and should be reviewed. |
| Staff | Started | 1 staff user (the owner, 2FA on). Other people, roles and limits are added in *Team & access*. See `STAFF_ROLES_GUIDE.md`. |
| Automatic checks | Passing | 224 automatic tests pass. |

## Not ready for a public launch
1. **Most existing MT5 traders cannot be matched by email**: 284 of 357 accounts have no email on MT5. The import is built and tested, but it has not been run on the live database (it needs your OK), and those accounts need an email added in MT5 or by the client.
2. **Email is not set up** (`CRM_SMTP_HOST` is empty): sign-up emails, password resets and partner invitations cannot be sent.
3. **The app is still in developer mode** (`CRM_DEBUG=1` in `.env`). It must be off for a live server.
4. **No live server yet:** no Windows server, domain, HTTPS, always-on service, scheduled backups or scheduled jobs.
5. **Database:** it runs on SQLite. Fine for testing and a small start; PostgreSQL is the plan in the PRD and is safer for many users and for backups.
6. **Legal texts** are drafts. The company details are filled in (legal name, registration number, registered office, regulator and licence number), but a lawyer must still read them and finish the remaining bracketed parts.
7. **No supervised test with real money** on the live server yet (small deposit, withdrawal, IB payout).
8. **IB plans, spread options, staff, blocked countries** are not entered yet.

## Still needed to finish (my side)
- Run the import on the live database after your OK: preview, import, then invitations in batches (needs email set up first).
- Move the database to PostgreSQL if chosen, and write the server setup steps (service, HTTPS, backups, scheduled jobs).
- Switch developer mode off, run a final security check on the live setup, and help with the live test.

## Needed from the owner
- Decision on the database: PostgreSQL (recommended) or stay on SQLite for the first weeks.
- A Windows server, a web address (domain), and the mailbox details for email, entered in `.env`.
- Decision on existing traders: should they be moved into the portal with an invitation email?
- Company details for the legal texts, and a lawyer's check.
- Then, on the live system: create IB plans, staff, blocked countries, the PAMM account; and run the live test below.

## Live test checklist (owner, with a small amount)
1. Log in as Owner, set up 2FA, add one staff person.
2. Sign up a new test client by email. Check the email arrives.
3. Upload KYC, approve it in the KYC queue.
4. Open a live account. Check it appears in MT5 with the right group.
5. Deposit a small amount, approve, check the MT5 balance. Withdraw it back.
6. Create an IB plan, approve a test partner, register a client through their link, trade a small lot, check the commission and pay it out.


## Local import run (9 Dec 2026)
Done on a **copy** of the database in `local-import/` (not tracked by git), from a saved read of the MT5 server. The real `db.sqlite3`, the MT5 server and email were not changed.
- 47 clients created, 58 MT5 accounts linked, 0 invitations sent. 299 accounts left out: 284 no email, 10 group not mapped, 4 already linked, 1 non-client account. The full list with a reason for each is in `local-import/skipped-accounts.csv`.
- Switching the database later is done in `.env` only: `CRM_DB_ENGINE=postgres` with `CRM_DB_NAME`, `CRM_DB_USER`, `CRM_DB_PASSWORD`, `CRM_DB_HOST`, `CRM_DB_PORT`, or `CRM_DB_PATH` for another SQLite file. Not yet tried against a real PostgreSQL server.
