# STG Markets CRM: who should get which role (one page)

Set this up once the live server is running: **Admin menu > Team & access** (`/settings/users/`). Only an **Owner** can add people or change their limits.

## 1. The five roles, in plain words

| Role | Who it is for | What it can do that others cannot |
|---|---|---|
| **Owner** | You and one trusted backup | Everything. Adds staff, sets limits, changes settings, countries, IB plans and rates. Never limited. |
| **Compliance** | The person who checks clients | Approve or reject KYC. Open identity documents. Login history and country access. |
| **Finance** | Accounts / payments | Approve deposits and withdrawals, wallets, IB payouts, Live P/L, copy trading and PAMM. Can also open identity documents and create MT5 accounts. |
| **Sales** | Dealers who bring in clients | Leads, pipeline and tasks. |
| **Support** | Chat and ticket team | Support tickets. Can reset a client's MT5 password. |

Built in, and not changeable by limits: only Owner and Finance see **Live P/L, IB partners, Copy trading and PAMM**. Only Owner and Compliance see **Login history and Country access**.

## 2. What each person should see (suggested)

F = Full, L = Look only, H = Hidden, "-" = the role never sees that area.

| Area | Owner | Compliance | Finance | Sales | Support |
|---|---|---|---|---|---|
| Clients | F | F | L | L | F (needed to reset MT5 passwords) |
| KYC and identity documents | F | F | L | H | H |
| Deposits, withdrawals, wallets | F | L | F | H | H |
| Support | F | L | H | L | F |
| Leads and tasks | F | H | H | F | H |
| Reports | F | L | F | L | H |
| Live P/L, summary, symbols | F | - | F | - | - |
| IB partners | F | - | F | - | - |
| Copy trading and PAMM | F | - | F | - | - |
| Bonuses and competitions | F | L | F | L | L |
| MT5 check and group mapping | F | L | L | H | H |
| Login history and countries | F | F | - | - | - |

Tips:
- If Support should **not** edit client details, keep Clients at Look only and let a Compliance or Owner person reset MT5 passwords instead.
- Give the real **Owner** role to two people at most: you and one backup.
- One login per person. Never share a login. Everyone sets up 2FA on the first login.
- When someone leaves, untick **Active** on their line in Team & access the same day.

## 3. Blocked countries

Set under **Admin menu > Country access** (`/settings/countries/`). Tick the countries you do **not** serve.

Usually blocked, but **confirm with your licence and your lawyer first**; this is not legal advice:
- Countries under international sanctions (for example Iran, North Korea, Syria, Cuba).
- Countries your licence or regulator does not allow you to serve.
- The United States, if STG does not hold a US licence.

A client from a blocked country cannot sign up, open an MT5 account or deposit. Their country is checked again if they change it. Existing clients can still log in and withdraw their money.

## 4. Send me, or enter yourself
- Each person: name, work email, role.
- Any change to the table above for your own team.
- The final list of blocked countries.
