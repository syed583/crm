# RameePay merchant API: what the portal's reference says

Read from the RameePay seller portal (API Documentation page). Only the reference was read. The credentials page and the balances were not copied, and no key or code appears here. The code for it is `clients/rameepay.py` (tested with no network; used by the RameePay deposit).

## How every call works (V2)
- Base address `https://apis.rameepay.io/v2`, JSON over HTTPS, `POST` only, called from the server only. V1 is deprecated and RameePay moved this account to V2.
- Three values come from the seller portal (APIs page), shown once: **Agent Code**, **Encryption Key**, **Signing Key**. Both keys are 64 hex characters (32 bytes): hex-decode and use as they are. Regenerating replaces both.
- Headers: `x-agent-code`, `x-timestamp` (milliseconds, within 5 minutes of RameePay's clock), `x-nonce` (random, 8 to 64 letters or digits, new each call), `x-signature`.
- Body: `{ "payload": "<encrypted>" }`. `payload` = base64 of `IV (12 bytes) + tag (16) + ciphertext`, **AES-256-GCM** with the Encryption Key, a fresh IV per call. `/balance` sends an encrypted empty object `{}`.
- Signature: `hex(HMAC-SHA256(Signing Key, "POST\n" + PATH + "\n" + agentCode + "\n" + timestamp + "\n" + nonce + "\n" + payload))`. PATH has no `/v2` (for example `/order/generate`).
- Answer: `{ "success": true, "payload": "<encrypted>" }`, decrypted with the same Encryption Key. Errors raised before sign-in (bad headers or signature, old timestamp, IP not allowed) come back as plain JSON `{ "success": false, "statusCode": 1101, "message": "..." }`.
- Every answer has a numeric **statusCode**; 1000 is success. The code branches on it, not on the words. Main ones: 1101 bad agent code/keys/signature, 1102 clock out of sync, 1103 IP not allowed, 1104 nonce reused, 1106 decryption failed, 1107 account inactive, 1108 too many requests (300 a minute; 20 a minute on withdrawals), 1201 validation, 1202 service not enabled, 1301 order id already used, 1302 order not found, 1505 not enough balance, 1509 payout rejected (nothing debited, retry with a new id), 1510 payout held (do not retry).
- The agent code and both keys stay on the server (`.env`: `RAMEEPAY_AGENT_CODE`, `RAMEEPAY_ENCRYPTION_KEY`, `RAMEEPAY_SIGNING_KEY`). Code: `clients/rameepay.py`. Its signature and encryption were checked against RameePay's own Node.js helper (the fixed vector in `clients/tests/test_rameepay.py`).
- **Sandbox:** RameePay support can give demo credentials for a tester IP. They go through the real authentication but return dummy answers (`"demo": true`, no order created, no money moved). An order id ending in F gives FAILED, P gives PENDING, anything else SUCCESS.

## Endpoints
| Call | Purpose | Main fields |
|---|---|---|
| `/order/generate` | Collection order (the customer pays by UPI or bank on RameePay's page) | in: `amount` (INR), `orderid` (4 to 35 letters or digits, unique), optional `rurl` (max 200), `note` (max 100). out: `url`, `orderid`, `merchantid` |
| `/order/status` | Status of an order by your id or the system id, last 60 days | `status` (PENDING, SUCCESS, SETTLED, FAILED), `amount`, `realAmount`, `utr`, `date` |
| `/withdrawal/account` | Bank payout (IMPS) from the RameePay wallet | in: `name`, `mobile` (10 digits), `account`, `ifsc` (11), `amount`, `orderid` (unique, max 45), optional `note` (3 to 20), `account_type` (savings/current). Debits amount + fee |
| `/withdrawal/status` | Payout status, last 15 days | `status` (PENDING, SUCCESS, FAILED, REFUNDED), `utr`, `transferMode` |
| `/balance` | Wallet balances | `payout_balance`, `unsettle_balance`, `settle_balance` |

## What is not built yet
- **Callbacks (webhooks): the V2 format is now documented** (one URL for pay-ins and payouts; headers as above; signature over `"WEBHOOK\n" + agentCode + "\n" + timestamp + "\n" + nonce + "\n" + payload`; decrypted `service` is `payin` or `payout`). `clients/rameepay.py` has `verify_webhook`, but **the CRM has no callback address yet**: a paid order is not credited automatically (see below).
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
