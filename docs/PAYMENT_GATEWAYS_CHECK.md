# Payment gateways: check and switch on

The online gateways are **RameePay** (India, rupees) and **X-Link** (Vietnam dong, Indonesia rupiah, Malaysia ringgit).
A gateway shows on the client's deposit page only when all three are true:

1. its keys are in `C:\crm\.env` (typed on the server, never in chat);
2. the USD rate for its currency is set (Settings > Gateways);
3. it is switched **On** (Settings > Gateways, Owner only).

Bank transfer, Card, Crypto and Other on the deposit page are manual requests: Finance checks each payment, then the CRM credits MT5.

## Check (read only)

Run on the server in PowerShell. It reads the CRM settings and `.env` only, connects to no gateway, and prints status and the
names of missing items, never a key or a link.

```powershell
cd C:\crm; .venv\Scripts\python manage.py shell -c "import os; from core import gateways as g, rates as rt; e=lambda n: os.environ.get(n, '').strip(); ok={'RAMEEPAY_ACCESS_KEY': lambda v: len(v) == 32, 'XLINK_BASE_URL': lambda v: v.startswith('https://')}; need=lambda x: ['RAMEEPAY_AGENT_CODE', 'RAMEEPAY_ACCESS_KEY'] if x.key == 'rameepay' else ['XLINK_BASE_URL', 'XLINK_SHOP_ID_' + x.currency, 'XLINK_API_KEY_' + x.currency, 'XLINK_METHOD_ID_' + x.currency]; bad=lambda n: (not e(n)) or (n in ok and not ok[n](e(n))) or (n.startswith('XLINK_SHOP_ID_') and not e(n).isdigit()); [print(x.name, x.country, '|', 'switched ON' if g.is_on(x.key) else 'switched OFF', '|', 'READY' if not [n for n in need(x) if bad(n)] and rt.rate_for(x.currency) is not None else 'missing: ' + ', '.join([n + (' (empty)' if not e(n) else ' (wrong format)') for n in need(x) if bad(n)] + ([] if rt.rate_for(x.currency) is not None else ['USD to ' + x.currency + ' rate']))) for x in g.GATEWAYS]"
```

Reading the result:

| Shown | Meaning | What to do |
|---|---|---|
| `missing: NAME (empty)` | that line is not in `.env`, or is blank | type it into `C:\crm\.env`, restart STG-CRM |
| `missing: NAME (wrong format)` | present but not valid (RameePay key must be 32 characters, X-Link shop id digits only, X-Link URL https) | correct it in `.env`, restart STG-CRM |
| `missing: USD to XXX rate` | no rate for that currency | Settings > Gateways: type the rate, Save |
| `READY` and `switched OFF` | everything is in place | Settings > Gateways: press On |

The `.env` names: RameePay `RAMEEPAY_AGENT_CODE`, `RAMEEPAY_ACCESS_KEY`; X-Link `XLINK_BASE_URL` and, per currency (VND, IDR, MYR),
`XLINK_SHOP_ID_<CCY>`, `XLINK_API_KEY_<CCY>`, `XLINK_METHOD_ID_<CCY>`.

## Result on stox50.ai, 11 December 2026

| Gateway | Status | Missing |
|---|---|---|
| RameePay India | switched OFF | nothing (READY) |
| X-Link Vietnam | switched OFF | USD to VND rate |
| X-Link Indonesia | switched OFF | USD to IDR rate |
| X-Link Malaysia | switched OFF | USD to MYR rate |

Nothing is switched on by code. Switching on and setting rates is the Owner's action in Settings > Gateways. Before real clients
use a gateway, make one small test deposit through it and check the money reaches the MT5 account. Once on, a gateway is shown
to every client, whatever their country.
