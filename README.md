# Forex Brokerage CRM

Standalone CRM for forex and futures brokers (lead to funded trader to retained client), licensed per broker per year.

This is its own project. It is **not** part of the Tradgo / US-STOCKS repository and shares no code, database or server with it.

- Planning document: `docs/PRD.md` (Phase 1 planning, 5 December 2026)
- Status: draft for planning, no build started
- First build step (per PRD section 11): read-only MT5 Manager API connection, verified group list

## Rules for this repo

- MT5 Manager credentials come from environment variables on the build machine only. Never in chat, documents or commits.
- `.env` files are ignored by git.
