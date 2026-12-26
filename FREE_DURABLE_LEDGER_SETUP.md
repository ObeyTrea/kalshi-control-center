# Free durable ledger setup (Render Free + Neon Free)

This project now supports a managed PostgreSQL risk ledger. The Render service filesystem remains ephemeral and is not accepted for production live-order risk state.

## Create a free Neon database

1. Open https://console.neon.tech/ and create a Neon account on the Free plan. Do not select a paid plan.
2. Create a PostgreSQL project in a US region.
3. In the Neon dashboard, copy the pooled connection string for the primary database. Keep it private.
4. In Render, open the existing `kalshi-demo-monitor` service → Environment.
5. Add `LIVE_RISK_DB` with the Neon connection string as its value. Do not add it to GitHub, a source file, or chat.
6. Save the environment change. This may trigger a deploy. Do not set `LIVE_TRADING_ENABLED=1`; production order execution remains disabled pending the remaining verification gates.

Neon's current Free plan is $0 and has no inactivity pause; compute scales to zero after five minutes idle and wakes on the next query. The Free plan has bounded usage/storage, so exceeding its quota can suspend compute until the allowance resets. It is suitable for development and controlled testing, not a substitute for independently backed-up production infrastructure.

## What the ledger guarantees

- PostgreSQL is required by the production order client's configuration; local SQLite paths are rejected.
- A transaction-scoped advisory lock serializes risk reservations across concurrent app requests.
- Client order IDs are unique in the database; duplicate IDs fail rather than silently reusing a reservation.
- Risk is reserved before an order request is sent.
- Reservations are conservative and are not automatically released after timeouts, cancels, or apparent rejections. A separate reconciliation workflow must confirm the exchange's final state before any risk is recycled.
- If the database is unavailable, the order client fails closed.

## Important remaining work

This is a storage foundation, not a completed live-trading release. Before real-money use, the app still needs:
1. An authenticated Demo-only test of accepted, rejected, partial, unfilled, timeout, duplicate-ID, cancel, and restart cases.
2. A durable order/fill/settlement reconciliation workflow that writes exchange order IDs and final states into the ledger.
3. Backup/export verification and a restore drill.
4. A validated, out-of-sample BTC 15-minute strategy with fees, spread, slippage, and settlement-basis alignment.
5. A separate operator review of production key scope and explicit order/risk configuration.

Never paste database URLs or Kalshi private keys into ChatGPT or GitHub. Configure secrets only in Render's encrypted environment settings.
