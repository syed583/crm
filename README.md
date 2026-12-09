# Forex Brokerage CRM

Standalone CRM for forex and futures brokers (lead to funded trader to retained client), licensed per broker per year.

This is its own project. It is **not** part of the Tradgo / US-STOCKS repository and shares no code, database or server with it.

- Planning document: `docs/PRD.md` (Phase 1 planning, 5 December 2026)
- Status: Phase 1 CRM built (see the sections below) and verified against the live MT5 server for account creation and balance operations. Multi-tenant, telephony, automatic KYC and payment webhooks are not built yet.
- First build step (per PRD section 11): read-only MT5 Manager API connection, verified group list

## Rules for this repo

- MT5 Manager credentials come from environment variables on the build machine only. Never in chat, documents or commits.
- `.env` files are ignored by git.

## Step 1: MT5 Manager connection

A small, read-only Python probe (`mt5_probe/`) that connects to the broker's MT5 server through the **MT5 Manager API**, lists groups, counts accounts per group, reads balances and open positions, and writes the verified group list. Nothing else gets built until this passes (PRD section 11).

### Which API, and why

| Option | What it is | Used here? |
|---|---|---|
| `mt5manager` (pip) | The **official MetaQuotes Manager API for Python**. Imports as `MT5Manager` and ships MetaQuotes' own `MT5APIManager64.dll`. Windows only. Needs a *manager* login on the MT5 server. | **Yes** |
| MT5 Manager API C++ / .NET SDK | The same Manager API as a native SDK, obtained from MetaQuotes or the hosting provider. More setup, same data. | No. Not installed on this machine and not needed because the Python package wraps the same DLL. |
| `MetaTrader5` (pip) | A *terminal* (client) API. It drives a desktop MT5 terminal logged in as one trading account. It cannot list groups or other people's accounts. | No. Only useful as a quick "can this PC reach the server" check with a demo account. |

The probe calls `Connect(server, login, password, pump_mode, timeout)` with the SDK's documented five arguments. The SDK also accepts a four-argument call, but then the fourth value is read as the pump mode, not the timeout. The probe only calls connect, read (`*Request*` / `*Get*`) and disconnect methods. The exact list is in `mt5_probe/probe.py` (`READ_ONLY_METHODS`) and is copied into every result file.

### What you need from the MT5 hosting provider

1. The MT5 server address as `host:port` (often port 443).
2. A **manager** login (a number) and its password. Ask for read rights to the client groups. This is not a trading login.
3. Nothing else. The SDK installs with `pip`.

### Install (Windows, 64-bit Python 3.10 or newer)

```powershell
py -3.14 -m pip install -r requirements.txt
```

If you have one Python only, `python -m pip install -r requirements.txt` works the same.

### Configure

Copy `.env.example` to `.env` and fill in the three values. The server can be given as `MT5_MANAGER_SERVER=host:port`, or as `MT5_MANAGER_HOST` plus `MT5_MANAGER_PORT` (default 443). `.env` is ignored by git. Never put these values in chat, documents or commits. You can also set them in the shell instead:

```powershell
$env:MT5_MANAGER_SERVER = "host:port"; $env:MT5_MANAGER_LOGIN = "1000"; $env:MT5_MANAGER_PASSWORD = "..."
```

### Run

```powershell
py -3.14 -m mt5_probe
```

Exit codes: `0` verified, `2` environment variables missing, `3` SDK not installed, `4` could not connect, `5` connected but the read failed. Every run rewrites two files:

- `docs/mt5_groups_verified.json`: `verified` flag, group names, account counts, balance/equity totals (sampled), open-position counts, and the field names the server returned for group, user, account and position objects.
- `docs/STEP1_RESULT.md`: a readable summary of the same run. When the connection has not been verified it says so and lists what is missing.

No credentials, server addresses or client personal data (names, emails, phones) are written to either file.

The Manager API DLL also creates a small `bases/` cache folder in the directory you run from. It is git-ignored and safe to delete.

### Test without a server

```powershell
py -3.14 -m unittest -v
```

Eight offline tests use a fake Manager API to cover the success path, a failed connection and missing configuration.

## CRM web app (Phase 1, started with the group mapping settings)

The CRM is a **Django** application (Python, the same language as the MT5 Manager API package). Django brings login, an admin panel, database migrations and forms out of the box. Local development uses SQLite; production will use PostgreSQL (PRD section 10).

Layout:

- `crm/` project settings and URL routes
- `mt5/` MT5 data: groups, group mappings, leverage options, product tiers, import runs, and the importer
- `portal/` staff settings pages: dashboard, group mapping, products, leverage
- `clients/` clients, KYC documents, MT5 trading accounts, audit log; client pages and staff client pages
- `mt5/manager_service.py` the only place the CRM writes to MT5 (create account, reset password, read balance), with a fake backend for local use
- `templates/`, `static/` HTML and CSS
- `mt5_probe/` the step-1 read-only probe, reused by the CRM for live sync

### Set up and run

```powershell
py -3.14 -m venv --system-site-packages .venv
```

```powershell
.venv\Scripts\python -m pip install -r requirements.txt
```

```powershell
.venv\Scripts\python manage.py migrate
```

Add `CRM_ADMIN_USER` and `CRM_ADMIN_PASSWORD` to `.env` (see `.env.example`), then:

```powershell
.venv\Scripts\python manage.py bootstrap_dev
```

This seeds leverage 1:100, 1:200, 1:500 and the Silver, Gold, Platinum and Diamond products, and creates the admin user. Load the groups and start the server:

```powershell
.venv\Scripts\python manage.py import_mt5_groups
```

```powershell
.venv\Scripts\python manage.py runserver 127.0.0.1:8765
```

Open http://127.0.0.1:8765 and log in with the admin user. The Django admin is at `/admin/`.

### Pages

- **Dashboard**: groups, accounts, open positions, how many groups are still unmapped, groups not in USD, recent imports.
- **Group mapping** (`/settings/groups/`): every MT5 group with its account count. For each group set the product, kind (live, demo, coverage, internal), book (A, B, mixed), default leverage, whether new accounts may be opened in it, and a note. Filter by name, kind and status. Groups are never typed in; they come from the import.
- **Products** and **Leverage**: editable lists, as PRD 5B and 5C require.
- **Import from verified JSON** re-reads `docs/mt5_groups_verified.json`. **Sync live from MT5** runs the read-only probe against the server with the credentials in `.env` and updates counts. Groups that disappear from the server are kept with their mapping and flagged.

On import, the CRM suggests a kind from the top-level folder (`real`, `demo`, `coverage`) and a book from the name suffix (`-A`, `-B`, or a split such as `10A90B`). These are suggestions only and are changed on the page.


### Clients, KYC and account opening (PRD 5A)

- **Register** at `/register/`: name, email, username, password, country, phone, the client's own currency and date of birth. No deposit. The client is logged in straight away.
- **Client home** (`/client/`): KYC status, live and demo accounts with balance and equity, buttons to open accounts, refresh a balance, or reset the trading or investor password.
- **KYC** (`/client/kyc/`): upload passport, national ID, driving licence, selfie or proof of address (JPEG, PNG or PDF, 10 MB max). The first upload records the client's consent to biometric processing. The client then clicks **Submit for review**. Files are stored under `media/` and are served only to staff through a logged download view. Automatic checks (OCR, face match, liveness; PRD 5D) are not built yet, so every case goes to the review queue.
- **Staff**: **Clients** list with search, **KYC queue**, and a **client detail** page to view documents, accept or reject each one, approve or reject KYC with a reason, open live or demo accounts for the client, reset passwords and see the audit trail.
- **Opening an account**: a live account needs approved KYC; a demo account does not. The choices offered are the groups marked *open for new accounts* with the matching kind on the Group mapping page, and the active leverage options. The CRM calls the Manager API `UserAdd`, records the MT5 login, and shows the login, password and investor password **once**. Passwords are never stored. Every reveal and reset is written to the audit log.
- **Extra accounts**: a verified client can open more live accounts, each with its own leverage.

#### Test mode versus the real server

`CRM_MT5_FAKE=1` in `.env` (the default in `.env.example`) uses an in-memory fake MT5 backend: accounts get logins from 900001 upward and nothing touches the real server. Pages show a "Test mode" banner. Set `CRM_MT5_FAKE=0` to create real accounts through the Manager API with the credentials in `.env`. Accounts remember which backend created them, so a fake account cannot be reset against the real server by mistake.

**Verified against the live server on 5 December 2026:** with `CRM_MT5_FAKE=0`, the staff page created MT5 login 410048 in the test group `real` > `B` > `Std` > `STG_test` at 1:100 through `UserAdd`. A read-only `UserRequest` afterwards showed the group, leverage, name, country and comment exactly as sent. `UserAdd` returns the user record with `Login` filled in.

`CRM_MT5_SERVER_NAME` is the server name shown to clients next to their login (what they type into the MT5 terminal).

Note: the MT5 server currently has no group under `demo`, so until the broker creates one and it is mapped as Demo, the demo button tells the client to contact support.


### Deposits, withdrawals and the balance view

- **Client** (`/client/money/`): request a deposit or a withdrawal on a live account with amount, method (bank, card, crypto, other) and a payment reference. Nothing moves until staff approve. Withdrawals need approved KYC and cannot exceed the balance minus withdrawals still pending.
- **Client balance view** (click a login on the client home page): balance, equity, credit, free margin and floating P/L read live from MT5, open positions with swap and profit, deals of the last 30 days with swap and commission, and a 30-day summary (closed P/L, swap, commission, deposits, withdrawals). If MT5 cannot be reached the page shows the last known figures and says so.
- **Staff** (`/transactions/`): the approval queue. Approving executes the balance operation on MT5 at once (`DealerBalance`), stores the MT5 deal ticket and the balance after. Rejecting records the reason. The client page also lets staff post a deposit, withdrawal, credit, bonus or correction directly, for money that arrived by bank transfer. Every movement is in the audit trail; the dashboard shows pending counts and completed totals.
**Verified against the live server on 5 December 2026:** a 1 USD deposit (MT5 deal 599079) and a 1 USD withdrawal (deal 599080) were executed on account 410048 through the staff posting code; `DealRequest` afterwards returned both deals with the CRM comments and the balance was back at 0. `DealerBalance` returns the deal ticket as an integer.

- MT5 deal actions used: balance (2) for deposits and withdrawals, credit (3), bonus (6), correction (5).

### Why a new account could not log in (and the fix)

MT5 groups have a permission "Enable connection". When it is off, accounts in that group cannot log in to the terminal, whatever the password. On this server that is the case for `real\B\CC\1` and `real\B\Std\STG_test` (the test group used for the first account, login 410048). The CRM now imports each group's permission flags, shows a **no login** tag on the Group mapping page, leaves such groups out of the account-opening choices, and refuses to create accounts there. To use STG_test, switch on *Enable connection* for the group in MT5 Administrator, then run a live sync. The server name clients must select in the terminal is read from the server at each live sync (`STGlobalMarketsLtd-Live-1` here) unless `CRM_MT5_SERVER_NAME` is set; `CRM_MT5_SERVER_ADDRESS` can add the host:port to type if the terminal does not list the server.


### MT5 check: matching the CRM with the server

Staff page **MT5 check** (`/mt5/check/`). It shows what the CRM is connected to (server name, address, manager login number, last live sync) and offers three read-only tools:

- **Look up a login**: the CRM asks the server for that login and lines it up field by field with its own record (login, group, leverage, name, email, balance, credit), plus whether the account is enabled and when it last logged in. If MT5 has the account but the CRM does not, staff can **attach** it to a client (no MT5 write). If the CRM has it but MT5 does not, the page says so.
- **List a group from the server**: every login MT5 holds in a group, marked "not in CRM" where the CRM has no record. This is how existing accounts created in MT5 Manager get linked to CRM clients.
- **Reconcile all** (`/mt5/reconcile/`): every CRM account checked against MT5 in one connection, with match, mismatch or missing status.

Every account row on the client and account pages has a **Check on MT5** link to the same lookup. If an account exists on the server but is not visible in the MT5 Manager terminal, the page lists what to check: the terminal must be connected to the same server name, the account must be requested or its group selected, and the manager login used in the terminal must have rights to that group.

### Sales, support, security and reports (rest of Phase 1)

**Leads and pipeline** (`/leads/`, `/leads/kanban/`): leads with source and UTM fields, tags, consents, owner and score. Duplicate detection by email or phone digits (flagged, not blocked). Auto-assignment rules by country/language with round-robin (Settings). Configurable scoring rules. Pipeline stages are editable (seeded with New, Contacted, Qualified, KYC pending, Funded, Active, Dormant, Churned); "Funded" and "Active" require a completed deposit. Kanban and list views. Convert a lead to a client in one click. CSV import (`/leads/import/`) and a web-form API: `POST /api/leads/` with header `X-API-Key` (key set in Settings). Clients who register themselves appear in the pipeline automatically; KYC submission and the first deposit move their card.

**Activities and tasks**: log calls (with outcome and duration), emails, WhatsApp messages, meetings and notes against a lead or client; click-to-call (`tel:`), click-to-WhatsApp and click-to-email links; email and WhatsApp templates with placeholders and an "approved" flag; follow-up tasks with due dates, a Tasks page (overdue, today, later) and dashboard counters. Call recording and local numbers wait for the telephony decision in PRD section 8.

**Client 360** (staff client page): profile with language, time zone, preferred channel, marketing consents and owner; contact actions; log forms; KYC documents with expiry warnings; accounts; money; one merged timeline of activities, tasks, transactions and audit entries.

**Support** (`/support/` for clients, `/support/staff/` for staff): tickets and live chat in one thread per conversation, polling every 5 seconds; internal staff notes hidden from the client; priorities, assignment, close and reopen; staff replies are emailed to the client when SMTP is configured (`CRM_SMTP_HOST`, `CRM_SMTP_PORT`, `CRM_SMTP_USER`, `CRM_SMTP_PASSWORD`, `CRM_FROM_EMAIL`).

**Roles** (Settings, Staff users): Owner, Finance, Sales, Support. Owner and Finance approve money, see the MT5 pages, group mapping and the live reports. Sales and Support see clients, leads, tasks, support and the general reports only. Owner edits settings and staff.

**Security**: staff logins require an authenticator app (TOTP, works with Google/Microsoft Authenticator, Authy, 1Password); clients need one before any MT5 password is shown or reset; one code cannot be replayed. Sessions expire after `CRM_SESSION_HOURS` (default 8) and on browser close. Optional staff IP allow-list with `CRM_STAFF_IP_ALLOWLIST=1.2.3.4,10.0.0.0/24`. Audit log of logins to MT5 data, money, KYC, settings and role changes. An Owner can reset a user's 2FA from the Staff users page. Set `CRM_REQUIRE_2FA=0` only for local experiments.

**Reports** (`/reports/`): leads by source, conversion by stage, agent performance, funded clients per month, money in the period with CSV export, churn signals.

**Settings** (`/settings/general/`): company name, brand colour and logo (applied to every page), support email, lead API key, retention years and KYC expiry alert days; links to pipeline stages, templates, scoring, assignment, products, leverage and group mapping.

**Not in this build**: multi-tenant data isolation and white-label domains, telephony (PRD 8 decision), automatic KYC checks (OCR, face match, liveness), payment-provider webhooks, affiliate/IB programme, calendar sync, multi-language UI. Each is a separate piece of work listed in the PRD phases.

### Client extras: profile, offers, partner programme, competitions, copy trading, PAMM

- **My profile**: details, preferred contact channel, marketing consents, verification and 2FA status, account manager.
- **Offers** (`/client/offers/`): deposit bonuses defined by the Owner under Settings. Automatic offers are added as credit or bonus the moment a deposit is approved; claim offers wait for the client to press Claim. Rules: percent, minimum deposit, cap, product, once per client, KYC required, start and end.
- **Partner programme (IB), multi-level** (`/partner/`, inside the normal client portal: one login, a *Partner (IB)* link in the client menu; the old `/partner/login/` and `/partner/join/` addresses only forward to the normal ones): an IB tree up to a depth the Owner sets (IB network limits, default 5). A top IB gets a plan from the Owner (USD per standard lot, per symbol family, optional deposit share and CPA). An IB the Owner has switched on can invite sub-IBs and give them rates; a sub-IB's rate can never be above the rate above it, and the IB above earns the **difference** on every lot (rates 10, 8, 5, 3 pay 2, 3, 2, 3). A new sub-IB waits for staff approval. A client belongs to one IB from a date; moving a client or a whole branch keeps earlier trades on the old path. Earnings are recorded once per MT5 closing deal, are never deleted (corrections are linked negative entries), can be held for N days, and are paid out by Finance. Admin: `/ib/` list, `/ib/tree/` network, `/settings/ib-network/` limits, "Introducing broker" on each client.
- **Competitions** (`/client/competitions/`): the Owner creates contests (period, live/demo, minimum equity, prizes). Clients join with an account; the leaderboard ranks return on equity since joining, net of deposits and withdrawals, refreshed from MT5. Names are shown as nickname or first name only.
- **Copy trading** (`/client/copy-trading/`): a client offers a live account as a strategy (approved by Finance); followers copy it proportionally to equity or by a fixed ratio with a lot cap. The engine `python manage.py run_copier` mirrors new and closed master deals onto followers. It is **off** until the owner presses *Turn copying on* on the staff Copy trading page; then the CRM server copies by itself every few seconds. While off, nothing new is copied but trades already copied still close with the master. Test on demo or small test accounts before offering it to clients. Performance fees are settled per period from followers' net closed profit to the strategy account (`run_trading_jobs --settle-fees`).
- **PAMM** (`/client/pamm/`): balance-based pooled funds. Investing moves money from the investor's account into the manager's master account and issues units at the current value per unit; redeeming returns units times the current value, minus the manager's fee on profit. Works on a plain MT5 server because trades are not split; the manager trades the pooled balance.
- **Live P/L and Summary** (Owner/Finance): open positions per group and symbol, clients' floating P/L, read from the MT5 Manager. The client page has "Match all with MT5 now" to compare each account with the server.
- **Symbols by group** (`/books/symbols/groups/`, Owner/Finance): every symbol one MT5 group can trade and which instrument it is.
- **Not in the CRM on purpose:** liquidity-provider and coverage accounts, the Tools for Brokers bridge and LP tallies were removed; the CRM talks only to the MT5 Manager API. A copy of the old LP data is in `backups/` on the PC that ran it.

Scheduled jobs for a server: `run_ib_commissions` (daily), `run_trading_jobs` (every few minutes; add `--settle-fees` monthly), `run_copier` (continuously, as a service).

### Live P/L board (Owner / Finance)

`/reports/live-pnl/` ("Live P/L" in the top bar) refreshes from MT5 every 10 seconds after each answer: per user balance, credit, equity, margin, free margin, margin level, open positions, lots and floating P/L, with totals, plus the open positions list. Scopes: CRM clients, all MT5 users in the market, one group, or a whole folder (every group under a prefix) with a per-group summary. It uses MT5 group masks (`real\MX*`, `*`), so each refresh is two or three server requests. Pause freezes the screen. USD totals on the Live P/L board and the client accounts report include USD accounts only; accounts in other currencies (for example the CNT groups) are listed but reported separately, which is how a risk system totals balances.

### Client portal layout

- **Signup** (`/register/`): first and last name, email (used as the login), phone with country dial code, country of residence, date of birth (18+), password with strength rules, optional partner code, preferred contact, terms acceptance and marketing consents. **Login** accepts the email or a username.
- **Client home** (`/client/`): user details and KYC status; MT5 account cards with live balance, credit, equity, floating P/L and open positions; Open real account (after KYC) and Open demo account; a button column with Deposit, Withdraw, Support, Claim, Summary and Partner; then **Offers for you** boxes, then Social trading, PAMM funds and Competitions boxes.
- **Home page boxes** are managed by the Owner under Settings, "Client home page boxes": title, text, badge, picture, button text and link, optional link to a bonus rule (shows its terms), dates, order. With no boxes, active bonus rules are shown instead.

### Tests

```powershell
.venv\Scripts\python manage.py test
```

Runs the probe, importer, settings-page and client-flow tests (68 in total, no server needed).


### Importing the people who already trade on MT5
`All MT5 accounts > Import into the CRM` (Owner only), or `python manage.py import_mt5_users`. It reads the MT5 server (never writes to it), keeps only accounts in groups mapped as **live**, and matches them to CRM clients by email (same email, any letter case, is one person). Step 1 creates the missing clients (no password, KYC not started) and links their MT5 accounts; it can be repeated safely. Step 2 emails each imported client a link to choose a password (works 14 days), 50 per click, and a client is marked invited only after the mail server accepted the message. Nothing is sent while email is not set up. Accounts with no email, in unmapped groups, demo accounts and staff emails are left out and listed on the page. The command previews unless `--apply` is given.

Saved read for offline work: `python manage.py import_mt5_users --save-read file.json` reads the server once (read only); `--from-read file.json` then previews or imports from that file without connecting; `--skipped-csv file.csv` writes every left-out account with its reason. The database is chosen in `.env` (`CRM_DB_PATH`, or `CRM_DB_ENGINE=postgres` with `CRM_DB_NAME`, `CRM_DB_USER`, `CRM_DB_PASSWORD`, `CRM_DB_HOST`, `CRM_DB_PORT`).
