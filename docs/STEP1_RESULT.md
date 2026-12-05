# Step 1 result: MT5 Manager API connection

This file is written by `python -m mt5_probe` on every run. Do not edit by hand.

- Last run (UTC): 2026-12-05T10:58:50Z
- Status: **NOT VERIFIED**
- Probe version: 0.1.0

## Integration route

The probe uses the official MetaQuotes **MT5 Manager API for Python** (pip package `mt5manager`, imports as `MT5Manager`). It ships the MetaQuotes `MT5APIManager64.dll`, so no separate C++ or .NET SDK is needed. It is Windows only and needs a *manager* login on the broker's MT5 server. The `MetaTrader5` pip package is a different thing: it drives a desktop terminal with a *client* login and cannot list groups or other accounts.

## Environment on the build machine

- Python: 3.14.4 on Windows 11
- `mt5manager`: installed, version 5.0.6180
- Environment variables: **missing** `MT5_MANAGER_SERVER`, `MT5_MANAGER_LOGIN`, `MT5_MANAGER_PASSWORD`

## What happened

The connection to an MT5 server has **not yet been verified**.

Reason:

```
Missing environment variable(s): MT5_MANAGER_SERVER, MT5_MANAGER_LOGIN, MT5_MANAGER_PASSWORD.
Copy .env.example to .env and fill in the values from your MT5 hosting provider. (MT5_MANAGER_HOST plus MT5_MANAGER_PORT can replace MT5_MANAGER_SERVER.)
```

## What is still needed

- From the MT5 hosting provider: the server address (host:port), a **manager** login and its password, with read rights to the client groups.
- Put them in `.env` (copy `.env.example`) or set them in the shell. Never in chat, documents or git.
- Run `python -m mt5_probe` again. When it passes, this file and `mt5_groups_verified.json` are rewritten with the real group list.

Until this says VERIFIED, do not start account creation, KYC or the client view (PRD section 11).
