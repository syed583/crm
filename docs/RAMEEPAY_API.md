# RameePay merchant API: what the portal's reference says

Read from the RameePay seller portal (API Documentation page). Only the reference was read. The credentials page and the balances were not copied, and no key or code appears here. The code for it is `clients/rameepay.py` (tested with no network, **not used by the CRM yet**).

## How every call works
- Base address `https://apis.rameepay.io`, JSON over HTTPS, `POST` only.
- Body: `{ "agentCode": "...", "reqData": "<encrypted>" }`. Only `/balance` has no `reqData`.
- `reqData` and the answer's `data` are encrypted with **AES-256-GCM**: the key is the 32-character access key, a fresh 12-byte IV per call, output = base64 of `IV + 16-byte tag + ciphertext`.
- Answer: `{ "success": true, "data": "<encrypted>" }`. The real result, including business errors (`success:false`, `message`), is inside `data`. If the agent code is missing or the body cannot be decrypted, the answer is plain `{ "success": false, "message": ... }`.
- The agent code and access key must stay on the server (`.env`: `RAMEEPAY_AGENT_CODE`, `RAMEEPAY_ACCESS_KEY`).

## Endpoints
| Call | Purpose | Main fields |
|---|---|---|
| `/order/generate` | Collection order (customer pays by UPI or bank on RameePay's page) | in: `amount` (INR), `orderid` (4 to 35 letters or digits, yours), optional `rurl`, `note`, `upiid`. out: `url`, `orderid`, `merchantid`. The same `orderid` within 10 minutes returns the same url |
| `/order/status` | Status of an order by your id or the system id | out: `status` (PENDING, SUCCESS, FAILED, SETTLED), `amount`, `realAmount`, `utr`, `payerAddress`, `upiMatch`. No `success` field on a good answer |
| `/withdrawal/account` | Bank payout (IMPS) from the RameePay wallet | in: `name`, `mobile` (10 digits), `account`, `ifsc` (11), `amount`, `orderid` (reuse is refused), optional `note`. The wallet is debited at once |
| `/withdrawal/status` | Payout status, last 15 days | `status` (PENDING, SUCCESS, FAILED, REFUNDED), `utr`, `transferMode` |
| `/account/verification` | Penny-drop check of a bank account | out: bank-registered name and a match score. Costs the verification fee |
| `/balance` | Wallet balances | `payout_balance`, `unsettle_balance`, `settle_balance` |

## What is not in the reference
- **Callbacks (webhooks):** the reference mentions them but does not give the message format or a signature. The portal has a *Callbacks Report* page (empty so far), so the format can only be seen after a first test payment. Until then the CRM can poll `/order/status`, which RameePay itself recommends.
- **A test (sandbox) address:** none is mentioned.
- **Currency:** collections and payouts are in **Indian rupees (INR)**. Your clients deposit in USD.

## Decided and built: the dollar rate for deposits
- The Owner sets a **fixed USD to INR rate** in *Settings > Dollar rate for RameePay* (default **100**; allowed 1 to 1000; only the Owner can change it). Every change is written down with who, when, the old and new rate, and an optional reason.
- A client who deposits by **UPI / bank in INR (RameePay)** sees the rupee amount before paying. The CRM makes a collection order for dollars x rate: **$50 becomes an order of 5,000.00 INR**. The order keeps the rate it was made with.
- The deposit stays **pending** after the order is made. Crediting the MT5 account on payment is not built yet (finance confirms it, as every deposit today, or the status check is added next).
- Withdrawals and fees are not part of this: the method is refused for withdrawals.

## Still to decide before the rest is wired in
1. **Crediting a deposit:** when the order is SUCCESS, credit the MT5 account automatically, or let finance approve each one? (RameePay's `realAmount` can differ from the order amount.)
2. **Withdrawals:** pay clients' withdrawals by IMPS from the RameePay wallet, or keep paying by hand?
3. **Fees:** who pays RameePay's fee, the client or the company?
4. **Which clients:** only Indian clients with an INR bank account or UPI?
