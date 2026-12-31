> **Current source of truth:** [Cross-platform project state](docs/CROSS_PLATFORM_PROJECT_STATE.md). Verified against GitHub, Render, and Neon on 2026-12-31 03:13:48 UTC. The historical setup notes below may contain superseded descriptions; use the linked state document and the latest Neon `btc_chatgpt_reviews` checkpoint for current operating facts. Secret values are never copied into documentation.

# Kalshi Control Center — monitored paper-trading build

This repository currently provides a password-protected web monitor, public Kalshi market reads, optional authenticated read-only account snapshots, and a local SQLite paper ledger.

## Current operating boundary

- **Production real-money orders are OFF.** The production order client in `kalshi_live.py` is isolated and is not imported or called by `app.py`.
- The app does not yet have a validated BTC 15-minute directional strategy, a historical backtest with fees/slippage, an automated scheduler, or a Demo order lifecycle wired into the dashboard.
- The current dashboard's tight/wide spread labels are liquidity observations only. They are not predictive signals and must not trigger orders.
- Paper trading is local simulation only. The paper engine caps each position's total cost at $1,000.00, enforces a $100.00 daily worst-case paper-loss limit, and blocks duplicate unsettled tickers.
- SQLite on Render's free filesystem is ephemeral. Do not treat it as durable risk state or production-grade order accounting.
- Never put API credentials in GitHub or chat. Configure secrets only in the hosting provider's encrypted environment settings.

## Kalshi API environment rules

Kalshi separates Demo and Production credentials and hosts. Every GET, including authenticated reads, belongs on the environment's read host. POST/PUT/DELETE belong on that environment's trading host.

| Environment | GET/read host | Order/write host |
|---|---|---|
| Demo | `https://external-api-read.demo.kalshi.co/trade-api/v2` | `https://external-api.demo.kalshi.co/trade-api/v2` |
| Production | `https://external-api-read.kalshi.com/trade-api/v2` | `https://external-api.kalshi.com/trade-api/v2` |

Order submission uses the current V2 endpoint `POST /portfolio/events/orders`. A successful HTTP 201 means accepted, not necessarily filled; callers must reconcile `fill_count` and `remaining_count`.


## Production read-only key setup

The dashboard's Production account panel checks the configured key setup without displaying or logging private-key contents.

1. In Render, open the `kalshi-demo-monitor` web service and select **Environment → Secret Files**.
2. Add the matching Production PEM file as a Secret File named exactly `kalshi_production_private_key.pem`.
3. Confirm its mounted path is `/etc/secrets/kalshi_production_private_key.pem`.
4. Confirm `KALSHI_PRIVATE_KEY_PATH=/etc/secrets/kalshi_production_private_key.pem` and that `KALSHI_API_KEY_ID` is the matching Production key ID.
5. Save/redeploy. In the dashboard, the Production panel reports file presence and whether the PEM parses. It then makes read-only balance and positions requests to verify the key pair.

The app intentionally does not provide a browser-based private-key upload form: Render Secret Files are managed by Render, and the current service has no secure persistent secret-upload mechanism. Never paste the PEM into the dashboard, chat, GitHub, logs, or an ordinary environment variable. A valid PEM parse does not prove the key ID matches; only a successful authenticated read-only request does. Real-money orders remain disabled.

## Kalshi Demo connection

The dashboard has a separate Demo connection panel. Configure these Render environment variables using a key created inside the Demo account at https://demo.kalshi.co/:

- `KALSHI_DEMO_API_KEY_ID`: Demo API Key ID
- `KALSHI_DEMO_PRIVATE_KEY_PATH`: `/etc/secrets/kalshi_demo_private_key.pem`
- Upload the matching Demo private key as a Render Secret File named exactly `kalshi_demo_private_key.pem` (not as an environment-variable name). Render mounts it at `/etc/secrets/kalshi_demo_private_key.pem`. The legacy `KALSHI_DEMO_PRIVATE_KEY` environment variable is supported only as a fallback; never commit or paste the PEM into GitHub or chat.

The Demo adapter uses only the Demo read host `https://external-api-read.demo.kalshi.co/trade-api/v2`. It never falls back to `KALSHI_API_KEY_ID` or `KALSHI_PRIVATE_KEY`, and it never sends orders. The Demo dashboard checks authenticated balance/positions and the public Demo market feed. Production remains separate and real-money trading remains disabled. The operator must create and configure Demo credentials; the app cannot create or recover the private key.

## Run locally

```bash
python -m pip install -r requirements.txt
python -m py_compile app.py paper_engine.py kalshi_live.py test_*.py
python -m unittest discover -v
python app.py
```

Open `http://localhost:10000`. Configure `APP_PASSWORD` before exposing the app. The health endpoint is `/healthz`.

## Paper engine example

```python
from paper_engine import PaperEngine, PaperOrder

engine = PaperEngine()
engine.place(PaperOrder("DEMO-TICKER", "yes", 25, 2))
print(engine.status())
# Settle only after independently confirming the official market outcome:
engine.settle("DEMO-TICKER", "yes")
```

## BTC 15-minute read-only prediction test

The dashboard exposes `/api/btc/prediction-test` behind the same app password. `btc_prediction.py` selects the nearest closing open `KXBTC15M` market, reads its public order book, obtains BTC-USD spot and recent one-minute candles from Coinbase, estimates a normal-model YES probability, and compares it with the Kalshi midpoint. It never submits an order. Kalshi settlement uses the CF Benchmarks BRTI index; Coinbase is only a proxy, so this output is exploratory and not settlement-grade or validated. GitHub Actions runs the offline prediction-model smoke test after unit tests.

Run manually with `python btc_prediction.py`.

## Durable live-risk storage foundation

For a no-cost PostgreSQL-backed risk ledger, follow [FREE_DURABLE_LEDGER_SETUP.md](FREE_DURABLE_LEDGER_SETUP.md). Production order configuration now rejects local SQLite paths and requires a managed PostgreSQL URL. This does not enable live orders; reconciliation and strategy validation remain mandatory.

## Current BTC auto-bot operating rules

The authoritative research and safety handoff is [AUTO_BOT_LEARNED_RULES.md](AUTO_BOT_LEARNED_RULES.md). It records the inclusive 1%-999% directional model-edge eligibility band, separate 1-999 integer signal-strength provenance, timestamped pre-settlement quote requirements, CF-BRTI-only qualification, the $1,000 paper all-in trade ceiling, the $100 paper daily worst-case loss limit, and the current validation status. The live-trading switch remains disabled and the emergency stop remains active.

The independent public BTC collector is scheduled at UTC minutes 10, 25, 40, and 55. The GitHub Actions `render-free-keepalive.yml` watchdog wakes the existing Render Free service every five minutes, then calls the authenticated `/api/btc/collect` recovery endpoint using the `RENDER_APP_PASSWORD` repository Actions secret (the same value as Render `APP_PASSWORD`; the default username is `operator`). The endpoint checks the independent collector's own persisted `btc_public_collection_runs` table and requests a recovery only when the last successful, quality-passing run is more than 14 minutes old. It collects only the current scheduled slot, and only while that slot is no more than 10 minutes old; it never fabricates observations for older missed slots. The in-process collector and watchdog share the database advisory-lock and duplicate-slot guard. This reduces dependence on an in-process timer surviving idle spin-down without adding a service or paid plan. GitHub scheduled jobs can still be delayed, so the watchdog must verify persisted freshness and report gaps rather than claim perfect cadence. Research validation requires at least 500 chronological holdout markets, 100 unique qualifying holdout trades, positive net P&L after fees/slippage, and a model Brier score better than the market-midpoint baseline. These gates do not authorize live orders.

## ChatGPT + Auto-Bot shared research ledger

The existing Render Auto-Bot remains the source of timestamped market observations, CF-BRTI benchmarks, paper-trade lifecycle records, and official settlement joins. At startup it also ensures the append-only `public.btc_chatgpt_reviews` table exists in the same Neon `kalshi_ledger` database. This does not create another service or database.

ChatGPT can read the bot's source observations and validation results from that same Neon project, then append a separate review record to `btc_chatgpt_reviews`. Each review uses a unique `review_key`, identifies its source observation IDs/cutoff, and stores findings and follow-up research actions as JSON. Reviews are annotations: they never rewrite source observations, settlement labels, paper trades, risk controls, or execution settings.

ChatGPT does not run continuously in the background. It can inspect and append reviews when a ChatGPT session is active; the Render Auto-Bot continues its independent 15-minute schedule. The bot does not automatically turn ChatGPT suggestions into trading rules. Live execution remains disabled.

## Readiness gates before any unattended trading

1. Implement a BTC 15-minute strategy with explicit entry/exit rules, no-lookahead data, fee and slippage assumptions, and out-of-sample evaluation.
2. Backtest on timestamped historical observations and publish trade count, expectancy, drawdown, win rate, and sensitivity results. Do not infer edge from a small sample.
3. Implement a Demo-only order adapter using Demo credentials and the current V2 schema.
4. Test accepted, rejected, partially filled, unfilled IOC, timeout/unknown outcome, duplicate client order ID, cancel, and restart/reconciliation cases against Demo.
5. Add persistent storage, fill/settlement reconciliation, open-order and position limits, idempotency, emergency stop, and monitoring/alerts.
6. Have the operator explicitly confirm the live risk limits before a separate Production release. No Production release is part of this build.

## Deployment

Render settings: Python, build command `pip install -r requirements.txt`, start command `python app.py`, health check `/healthz`. Configure a strong `APP_PASSWORD` in Render environment settings. On the current free plan, local SQLite files may be lost on restart/redeploy; persistent risk accounting requires durable storage.

## Test scope

GitHub Actions compiles the application, paper engine, isolated order module, and all test modules, then runs unittest discovery. Network order tests must use mocks unless explicitly run against a dedicated Kalshi Demo account.


## BTC 15-minute paper-entry rule

The paper-entry gate requires directional model-minus-market edge of 1%-999% inclusive, expressed in percentage points (decimal probability gap multiplied by 100). YES uses model YES probability minus market midpoint; NO uses the inverse. The integer `signal_strength_score` from 1 through 999 remains a separate ranking/provenance field and is not the eligibility threshold. A candidate must also have a causal Kalshi public orderbook snapshot, at least one contract of selected-side executable ask depth, and pass existing timestamp, duplicate-market, fee/slippage, and daily-risk checks. Paper all-in cost is $0.01-$1,000 per trade; the $1,000 cap is not a target. Paper execution remains separate from Production and never submits exchange orders.
