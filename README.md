# Forex Brokerage CRM

Standalone CRM for forex and futures brokers (lead to funded trader to retained client), licensed per broker per year.

This is its own project. It is **not** part of the Tradgo / US-STOCKS repository and shares no code, database or server with it.

- Planning document: `docs/PRD.md` (Phase 1 planning, 5 December 2026)
- Status: build step 1 passed on 5 December 2026. The probe connected read-only to the live MT5 server and recorded 239 groups and 335 accounts (see `docs/STEP1_RESULT.md`)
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
- `portal/` the web pages: dashboard, group mapping, products, leverage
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

### Tests

```powershell
.venv\Scripts\python manage.py test
```

Runs the importer and page tests plus the probe tests (19 in total, no server needed).
