# Product Requirements Document (PRD)
## Forex Brokerage CRM (Phase 1 Planning)

**Owner:** syedwaquas
**Related:** Forex brokerage setup offering, CRM product (white-label / licence)
**Status:** Draft for planning. No build started.
**Date:** 5 December 2026

---

## 1. Purpose

Build a CRM for forex and futures brokers. It manages the full client lifecycle, from first lead to funded trader to retained client, and gives sales, support and compliance teams one place to work.

It is also the CRM component of the broader forex-brokerage offering (offshore licensing, white-label platform, risk management). It must work as a standalone product that brokers can license on a yearly basis.

## 2. Problem

- Brokers lose leads because follow-up is slow or manual.
- Sales teams cannot see a client's full history: calls, emails, deposits, trades, KYC status.
- Compliance is handled in spreadsheets, which makes audits hard.
- Generic CRMs (Zoho, HubSpot, Salesforce) are not built for trading: they do not know about deposits, accounts, MT4/MT5 logins, leverage or KYC tiers.
- Calling costs. Per-minute telephony billing makes a calling-heavy CRM too expensive to resell. Pricing has to be licence-based.

## 3. Goals and Non-Goals

**Goals (Phase 1)**
1. Capture leads from web forms, landing pages, ads and IB/affiliate partners.
2. Assign, track and follow up leads through a configurable pipeline.
3. Show a 360-degree client view: profile, KYC status, accounts, deposits, withdrawals, trades, notes, calls.
4. Support calling and messaging without per-minute charges to the licensee's end user (see Section 8).
5. Basic role-based access and an audit log.
6. Multi-country setup: language, currency, time zone, local phone numbers.

**Non-goals (Phase 1)**
- Being a trading platform or a broker's matching engine (MT4/MT5 stays the trading platform).
- Full marketing automation suite.
- Built-in payment processing (integrate instead).
- Native mobile apps (responsive web first).

## 4. Target Users

| Role | Needs |
|---|---|
| Brokerage admin / owner | Dashboards, licence settings, team and permissions |
| Sales agent / account manager | Lead queue, call logs, follow-up tasks, client notes |
| Affiliate / IB manager | Referral tracking, commission visibility |
| Support agent | Client history, tickets, account status |
| Compliance officer | KYC/AML status, audit trail, document store |
| Finance | Deposit and withdrawal view, reconciliation exports |

## 5. Core Concepts (Data Model, high level)

- **Tenant:** one brokerage using the CRM (multi-tenant, data isolated per tenant).
- **Lead:** a prospect before a trading account exists.
- **Contact / Client:** a person linked to one or more accounts.
- **Account:** a trading account (e.g. Silver, Gold, Platinum, Diamond tiers) with MT4/MT5 login, currency, leverage.
- **Deal / Pipeline stage:** Lead → Contacted → Qualified → KYC pending → Funded → Active → Dormant / Churned.
- **Transaction:** deposit, withdrawal, bonus, transfer.
- **Activity:** call, email, WhatsApp message, note, task, meeting.
- **Affiliate / IB:** partner, referral link, referred clients, commissions.
- **Document:** KYC files, agreements, with expiry dates.

## 5A. Account Opening Flow (confirmed)

1. **Register and log in.** The client creates a login. No deposit is required.
2. **KYC.** The client uploads the standard documents every broker requires. Verification is automatic.
3. **Real account.** After KYC, the client clicks "Live account". The CRM creates the MT5 account automatically through the Manager API and assigns it to the correct group.
4. **Extra accounts.** A verified client can open more live accounts. Each account can be created with a different leverage option, chosen from the leverage list we offer.
5. **Demo account.** A client who has logged in but has not completed KYC can open a demo account.
6. **Login details.** The client can view and copy MT5 login details from the CRM and log in to MT5 directly. Password reveal must be protected (see Section 7, 2FA and logging).
7. **Account data.** PnL, swap and slippage for each MT5 account appear in the client's view. The admin panel shows the same data plus group-level totals.

## 5B. MT5 Groups

- The CRM reads the MT5 group list from the Manager API. Groups are not hardcoded.
- Each group maps to a product, such as tier, leverage, spread, or demo versus live.
- Admins can assign or change the group mapping in settings, without a code change.

## 5C. Decisions (confirmed)

- **Connection test:** run by Claude Code on the build machine. Credentials are supplied there through environment variables, never in chat or in documents.
- **Leverage:** editable in the admin panel. Admins can add or change leverage options there.
- **Currency:**
  - MT5 accounts are always USD.
  - The CRM shows USD and the client's national currency.
- **Countries:** all countries are available. Registration requires a national ID or other national document. The list of accepted documents per country is still to be confirmed against what brokers accept.
- **Coverage account:** held separately. It is checked on the server and matched against CRM data.
- **Platform:** MT5 only. MT4 is out of scope.
- **Client support:** live chat, ticket system, and email, all three in the CRM.
- **Leverage values at launch:** 1:100, 1:200, 1:500 (editable in admin panel).
- **Data retention:** 7 years for KYC and transaction records (configurable in settings; confirm with licensing counsel).
- **Hosting:** the CRM runs on a Windows Server. The MT5 Manager API connection runs on the same machine or on the network next to the MT5 server.
- **Admin roles:**
  - Owner and risk/finance admin: coverage, LP, and A-book/B-book views, plus all client data.
  - Sales and support: client data only, with no coverage, LP, or book views.
- **A-book / B-book:** set inside the CRM. Each account or group is assigned to A-book or B-book by a rule the admin defines. The CRM then reports volume per book and matches it with the LP and coverage figures.

## 5D. KYC Module (built in-house, no third-party vendor)

1. **ID document capture and reading.** Client uploads a photo of the ID. OCR extracts name, date of birth, ID number and expiry date. The system checks the document is not expired.
2. **Face match.** Client takes a selfie. An open-source face-recognition model (for example ArcFace via InsightFace) compares it with the photo on the ID.
3. **Liveness check.** The system checks a real person is in front of the camera, not a photo, screen or mask. Open-source liveness models are the starting point. They are weaker against determined spoofing than commercial tools, so this is the highest-risk item.
4. **Manual review queue.** Cases below the confidence threshold go to a compliance officer, who approves or rejects them and records the reason.

**Rules**
- Face data and ID images are biometric and personal data. They are encrypted, access-restricted, and kept for the retention period in Section 7.
- Client consent for biometric processing is recorded before capture.
- Confidence thresholds are configurable in admin settings, so they can be tuned with real data.
- Licensing counsel must confirm that an in-house identity check meets the licence requirements before launch.

## 6. Functional Requirements

### 6.1 Lead management (must have)
- Import leads by CSV and by API.
- Capture leads from web forms with UTM and source tracking.
- Auto-assign by country, language or round-robin.
- Duplicate detection by email and phone.
- Lead scoring rules (configurable).

### 6.2 Pipeline and tasks (must have)
- Kanban and list views of pipeline stages.
- Follow-up tasks with due dates and reminders.
- Stage change rules (e.g. "Funded" only after first deposit).

### 6.3 Client 360 view (must have)
- Profile, country, language, time zone, preferred contact channel.
- Accounts and tiers, with MT4/MT5 login mapping.
- Timeline of all activity.
- KYC status and document list with expiry alerts.

### 6.4 Communication (must have)
- Log calls, emails and WhatsApp messages against the client.
- Click-to-call and click-to-message from the client page.
- Templates for email and WhatsApp (with approval status where the channel requires it).

### 6.5 Calling and numbers (must have, design decision needed, see Section 8)
- Local numbers per country (India, Indonesia, Vietnam, UAE, others as needed).
- Call recording with consent notice, stored with retention rules.
- Call logs with duration, outcome, and linked client.

### 6.6 Finance view (should have)
- Deposits and withdrawals per client, pulled from the broker's back office or payment provider.
- Basic reconciliation export (CSV, Excel).

### 6.7 Affiliates / IB (should have, can follow Phase 1)
- Referral links, referred-client attribution, commission report.

### 6.8 Reports and dashboards (should have)
- Leads by source, conversion by stage, agent performance, funded accounts per month, churn.

### 6.9 Admin and settings (must have)
- Users, roles and permissions.
- Pipelines, custom fields, tags, templates.
- Tenant branding (logo, colours, domain) for white-label licensees.

### 6.10 Integrations (should have)
- MetaTrader 4 / 5 server (account creation and status) through the broker's server or a bridge.
- Payment providers (deposit/withdrawal status webhooks).
- Email (SMTP or transactional provider).
- WhatsApp Business API.
- Calendar (Google / Outlook).
- Zapier / webhooks for everything else.

## 7. Compliance and Security (must have, not optional for a broker)

- **KYC / AML:** document capture, status workflow, expiry reminders, and audit trail of who changed what.
- **Data protection:** the UAE Personal Data Protection Law (PDPL) applies to Dubai-based operations. Check the law for each target market (India DPDP Act, Indonesia PDP law, Vietnam decree, and the licensing jurisdiction, e.g. Saint Lucia or Mauritius).
- **Access control:** role-based permissions, two-factor login, session timeout, IP allow-list option.
- **Encryption:** data encrypted in transit (TLS) and at rest. Sensitive fields (ID numbers, bank details) encrypted at field level and never stored in plain text.
- **Audit log:** immutable record of logins, edits, exports, deletions.
- **Retention:** configurable retention periods for personal data, call recordings and documents, with deletion on request.
- **Backups:** daily backups, tested restore, stored in a second region.
- **Marketing consent:** record consent for calls and messages per channel.

The offshore licence may impose its own record-keeping rules. Confirm these with the licensing counsel before the build.

## 8. The Calling Cost Question (key decision)

The concern is per-minute charges making calls too costly to sell. Options:

| Option | How it works | Cost to licensee | Your margin | Risk |
|---|---|---|---|---|
| A. You pay Twilio for all numbers and minutes, bundled into licence | Simple to build | Fixed licence fee | Low or negative on heavy users | High: unlimited calling breaks your margin |
| B. Bring your own telephony (BYOT) | Licensee connects their own Twilio / SIP account | Licensee pays the carrier directly | High (licence only) | Licensee must manage their own account |
| C. Licence with a fair-use minute pool | Included minutes per month, overage at cost plus margin | Predictable plus overage | Protected | Needs usage metering and billing |
| D. Browser-based VoIP with a SIP trunk provider | Calls over the agent's browser, routed by a SIP carrier | Carrier rate, usually lower than Twilio per minute | Medium | Setup complexity, quality varies by country |

**Recommendation for planning:** start with **B or C**. Do not promise unlimited calling in the licence until you have real per-minute carrier rates for India, Indonesia and Vietnam. Local-number availability and rates differ a lot by country, so get quotes first.

## 9. Non-Functional Requirements

- **Performance:** page loads under 2 seconds for a client view with 10,000 activities.
- **Availability:** 99.5% uptime target in Phase 1.
- **Scale (initial):** 50 tenants, 500 users, 1 million activity records.
- **Localisation:** multi-language UI and time zones. Right-to-left support is optional.
- **Accessibility:** WCAG 2.1 AA target for core screens.
- **Browser support:** current Chrome, Edge, Safari, Firefox.
- **Logs and monitoring:** error tracking and uptime alerts from day one.

## 10. Technology Choices (to decide, suggested defaults)

| Area | Suggested default | Reason |
|---|---|---|
| Frontend | React or Next.js | Common, easy to hire for |
| Backend | Node.js (NestJS) or Python (Django) | Your choice based on existing skills |
| Database | PostgreSQL | Relational data, strong reporting |
| Auth | Managed auth (e.g. Auth0, Clerk) or built-in with 2FA | Saves security work |
| Hosting | Cloud (AWS, GCP or Azure) with a UAE or Asia region | Latency and data residency |
| Telephony | Twilio or a SIP provider (see Section 8) | Decide after rate quotes |
| Files | Object storage with encryption | KYC documents |
| Background jobs | Queue (e.g. BullMQ, Celery) | Reminders, imports, webhooks |

Since you are new to building software, a **small, well-known stack** is better than a clever one. A standard web app with PostgreSQL and a managed auth service will be easier to maintain and to hand over later.

## 11. Phased Roadmap

**Build step 1: MT5 Manager connection (first, before any other feature)**
- Connect to the MT5 server through the Manager API.
- Read-only first: list groups, list accounts, read balances and positions.
- Confirm the connection works and record what the server returns (group names, counts, field names).
- Output: a verified group list. This list then drives the group mapping in Section 5B.
- Only after this step passes do we build account creation, KYC, and the client view.

**Phase 0: Decisions (1 to 2 weeks)**
- Confirm the target markets and licence model.
- Choose the calling model (Section 8).
- Get compliance review of the data and KYC requirements.
- Pick the tech stack and the team (in-house, freelancer, or agency).

**Phase 1: MVP (about 8 to 12 weeks for a small team)**
- Lead capture, pipeline, client 360 view, tasks.
- Logging of calls, emails and WhatsApp messages.
- Roles, permissions, audit log.
- Account mapping to MT4/MT5 (manual at first).
- One tenant fully working, then multi-tenant.

**Phase 2: Operations**
- Calling with recording, local numbers, call analytics.
- Finance view, deposit and withdrawal webhooks.
- Reports and dashboards.
- KYC document workflow with expiry alerts.

**Phase 3: Growth**
- Affiliate / IB programme.
- Marketing automation and campaign tracking.
- White-label branding per tenant, custom domains.
- Licence billing and self-serve onboarding for new brokers.

## 12. Success Metrics

- Time from lead to first contact: under 5 minutes.
- Lead-to-funded conversion rate tracked per source.
- Share of client records with complete KYC: target 95% or more.
- Support tickets about data errors: decreasing month on month.
- First paying licensee live within 3 months of MVP.

## 13. Risks and Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| Calling costs erode licence margin | High | Use BYOT or minute pool (Section 8) |
| Data protection breach | High | Encryption, access control, audit log, pen test before launch |
| Regulatory rules differ per country | High | Compliance review per market; configurable KYC fields |
| Scope creep into a full trading platform | Medium | Keep MT4/MT5 as the trading platform |
| Building too much before a first customer | High | Ship Phase 1 with one pilot broker first |
| Team skill gaps (new to building) | Medium | Use a managed stack and outside review of code |
| WhatsApp / telephony provider policy changes | Medium | Abstract the channel so it can be swapped |

## 14. Open Questions

1. Which markets first: UAE, India, Indonesia, Vietnam, or others?
2. Which MT5 groups should be mapped at launch, and how many are there now?
3. Sales plan: when and to whom will the CRM be sold (white-label)?
4. Calling: BYOT, minute pool, or fixed licence? (Section 8)
5. Who builds it: you with a developer, a freelancer team, or an agency?
6. What is the expected licence price per broker per year?
7. Which MT4/MT5 integration method will the pilot broker's server support?
8. Which KYC documents are required by each licensing jurisdiction?

## 15. Before We Build: Checklist

- [ ] Answers to open questions 1 to 6
- [ ] Calling model chosen and carrier rates collected for each country
- [ ] Compliance requirements list from the licensing counsel
- [ ] Tech stack chosen
- [ ] Clickable wireframes for: lead list, client 360 view, pipeline board
- [ ] MVP scope signed off (Section 11, Phase 1 only)

---

## Appendix: Suggested Next Steps for You

1. Answer the open questions in Section 14. Most of the build depends on questions 1, 4 and 5.
2. Ask Twilio and at least two SIP providers for per-minute rates in India, Indonesia and Vietnam.
3. Book one call with a licensing or compliance advisor to confirm data and KYC rules.
4. When you are ready to build, we can start with the wireframes and the data model, then the MVP in small steps.
