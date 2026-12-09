# X-Link payment API: what the public documentation says

Read from https://docs.x-link.asia (public pages). The staging app was not opened and no key was copied. Nothing in the CRM calls X-Link yet.

## Two ways to connect
- **Direct API / hosted checkout:** deposits by host-to-host or a payment link, and host-to-host payouts. Bank cards, crypto and e-wallets.
- **Acquiring processing:** deposits by **payment link**, payouts **host-to-host**, with a page for each currency (SGD, MYR, VND, IDR, PHP, THB, KHR, INR, PKR, NGN, KRW, BDT, JPY).

## Basics
- Base address: production `https://api.x-link.asia/api/v1`, staging `https://api.stage.x-link.asia/api/v1`.
- Header on every call: `X-API-KEY: <shop api key>` and `Content-Type: application/json`. The **shop id** and **API key** are in the *Developers* section of the X-Link app.
- JSON, field names in snake_case, `amount` is a string. 1000 requests a minute.
- The same `operation_number` sent twice gives the same answer (safe retries).

## Deposit by payment link (the one the CRM would use)
`POST /public/payment-links` with:

| Field | Notes |
|---|---|
| `shop_id`, `payment_method_type_id`, `operation_type` = `PAYIN`, `operation_number` (yours, unique), `payer_id`, `amount`, `currency` | required. Get the payment method ids from `GET /p2p/payment-method-types?shop_id=...&operation_type=PAYIN` |
| `callback_url` | HTTPS address that receives the status updates |
| `return_url` | where the client comes back to |
| `preferred_language` | `en`, `hi`, `ur`, `bn`, `si`, `vi`, `th`, `id`, `ko`, `ar`, `ms` |
| `metadata` | required, and different for each currency. **INR:** `account_number` (UPI ID), `account_name`, `phone_number` |

There is no separate "create operation" step for acquiring: the operation exists once the link is created. Check it with `GET /p2p/operations/{shop_id}/{operation_number}`.

## Payout (host-to-host)
`POST /p2p/sessions` with `operation_type` = `PAYOUT` and `metadata`. **INR:** `bank_code` (IFSC), `account_name`, `account_number` (bank account, not UPI).

## Status values
PENDING, PROCESSING, SUCCESS, FAILED, CANCELLED, REFUNDED, DECLINED.

## Callbacks (this is how a deposit can be credited safely)
- X-Link posts `{"event": "transaction.status.updated", "data": {operation_id, operation_number, status, initiated_amount, amount, currency, operation_type, ...}}` to the `callback_url`.
- Signature: header `X-Webhook-Signature` = HMAC-SHA256 (hex) of the **raw request body** with your **secret key** (given with your credentials). Compare in constant time. Other headers: `X-Webhook-Event`, `X-Webhook-Id` (unique, for repeat deliveries), `X-Webhook-Version`.
- Extra fields can appear: `actual_amount`, `merchant_fee`, `settlement_amount`, `settlement_currency`, `utr`. Ignore fields you do not know.
- Answer with any 2xx once accepted. Other answers are retried, so the same event can arrive more than once: use `event_id` (or `operation_number` with the status) to ignore repeats.

## Your shops and what each one needs for a deposit
| Shop | Id | Currency | `metadata` the payment link needs |
|---|---|---|---|
| STG_VND | 123 | Vietnamese dong | `bank_code`, `account_number`, `account_name` (the payer's bank account) |
| STG_IDR | 124 | Indonesian rupiah | `bank_code`, `customer_email`, `account_name`, `customer_phone` |
| STG_MYR | 125 | Malaysian ringgit | none |

Payouts need: VND `bank_code`, `account_name`, `account_number`; IDR `bank_code`, `customer_name`, `account_number`, `customer_email`, `customer_phone`; MYR `bank_code`, `account_name`, `account_number`.

So a client in Vietnam or Indonesia must give bank details (and for Indonesia an email and phone) before the payment link can be made. The CRM already holds name, email and phone. Bank code and account number would be typed on the deposit form. There is **no INR shop** here, so RameePay stays the choice for India.

## What I need from the owner before wiring it in
1. **A rate for each currency:** how many VND, IDR and MYR for 1 USD, and who changes it. The Settings page has this only for INR today. I would add one fixed rate per currency in the same way, with the same change log.
2. **The values in `.env`** (the names are ready, type the values yourself): the API key for each shop (`XLINK_API_KEY_VND`, `_IDR`, `_MYR`), `XLINK_SECRET_KEY` for the callbacks, and the `payment_method_type_id` for each currency (`XLINK_METHOD_ID_VND`, `_IDR`, `_MYR`). The ids come from `GET /p2p/payment-method-types` or the X-Link app.
3. **The callback address.** X-Link must be able to reach the CRM over https, so this waits for the live server (or a temporary tunnel for a staging test).
4. **How a deposit is credited:** automatically when X-Link says SUCCESS (with the amount it really received), or approved by finance?
5. **Which clients see it:** by country (Vietnam to the dong shop, Indonesia to the rupiah shop, Malaysia to the ringgit shop), or any client can pick.
6. Whether payouts (withdrawals) through X-Link are wanted later.
