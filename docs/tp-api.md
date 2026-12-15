# Trade bridge (TFB Trade Processor): the TP API

Notes from the "TP API reference" 4.14-10 (Tools for Brokers, support ticket SUN-52148). The CRM only reads.

- Address: `TP_API_URL` in `.env` is the host and port **without** `/api` (for example `https://live-stglobal.tp.tfb-cloud.com:2053`). Every call below starts with `/api`.
- Sign-in: `POST /api/Auth/Login` with `{"username", "password"}` gives `{"username", "jwt"}`. The token is good for 10 minutes; the CRM keeps it nine and sends it as `Authorization: Bearer <jwt>`.
- `GET /api/Auth/Version` needs no sign-in (TP API version, for example `15`).
- The TP user in `.env` should be one made only for reading (System settings, Users, in the TP). The CRM never calls the Set / Configuration / Shutdown / KillTrade calls.
- Not every call is in the guide; Swagger UI is installed with the Trade Processor.

| Call | What it gives | CRM function |
|---|---|---|
| `GET /api/Common/GetPlatforms` | platform names and types (0 MT5, 1 MT4, 4 MT5 coverage) | `tp_api.platforms()` |
| `GET /api/Common/GetDeals?PlatformName&From&To&DealType` | one row per LP execution: LP request and execution price, platform request and execution price, execution markup, broker and trader profit, LP name, book type, execution times | `tp_api.deals()` |
| `GET /api/Mt5/GetDealsData?PlatformName&From&To` | MT5 deal number, profit, commission, swap, LP price, LP request price (`RawOrderTimePrice`) | `tp_api.mt5_deals()` |
| `GET /api/Mt5/GetUsers?platformName` | login, group, country, leverage, currency | `tp_api.mt5_users()` |
| `GET /api/Common/GetNonTradingOrders?From&To` | orders the TP sent to LPs itself (continuous execution, switches, B-book hedging) | `tp_api.non_trading_orders()` |

Dates are UTC: `YYYY-MM-DDTHH:MM:SS` for `Common` calls, `YYYY-MM-DD HH:MM:SS` for `Mt5` calls. `Direction` is Buy or Sell.

`PlatformRequestPrice` is the platform's price when the TP received the order; it is the nearest thing to a requested price in the data, but it is not the price in the client's own order.

## Try it

```
.venv\Scripts\python.exe manage.py fetch_tp                  one day
.venv\Scripts\python.exe manage.py fetch_tp --days 7 --save   a week, kept in logs\bridge-deals-*.json (git-ignored; holds account logins)
.venv\Scripts\python.exe manage.py check_bridge               sign-in and platform names only
```

On the server, run the same from `C:\crm` with its own Python, as the user the CRM runs as.
