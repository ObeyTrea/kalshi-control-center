# BTC / Kalshi project — unified cross-platform state

**Verified cutoff:** 2026-12-31 03:13:48 UTC  
**Purpose:** One operational handoff reconciled across the existing GitHub repository, Render service, Neon database, and GitHub Actions. This document supersedes older status snapshots and any contradictory current-state wording in the historical README and operating handoff. It does not change architecture, credentials, execution settings, or source ledgers.

## 1. Canonical connected resources

| Platform | Verified resource | Current state |
|---|---|---|
| GitHub | `ObeyTrea/kalshi-control-center`, default branch `main` | Main commit `8a3679e0611e2ff9b06aed40e056d4edc57259ec` |
| Render | Workspace `ObeyTrea`; service `kalshi-demo-monitor`; ID `srv-dcmc6iu8bjmc73fq2p2g` | Live, not suspended, Free plan, Python, Oregon, one instance |
| Neon | Project `orange-cake-15947165`; branch `br-broad-mode-bfiedrnt` (`main`); database `kalshi_ledger` | Project ready; existing PostgreSQL ledger is authoritative |
| GitHub Actions | `Python checks`; `Keep Render Free Service Awake` | Latest observed runs #436 and #125 both succeeded |

Do not create replacement databases, services, repositories, collectors, or paid infrastructure. Preserve the existing database, tables, collection schedules, and safeguards.

## 2. GitHub ↔ Render deployment reconciliation

- Render service repository: `https://github.com/ObeyTrea/kalshi-control-center`.
- Render deploy branch: `main`; auto-deploy on commit is enabled.
- Current Render deployment: `dep-dcqrmuh42hec73cl7lk0`, status `live`.
- Deployed commit exactly matches GitHub `main`: `8a3679e0611e2ff9b06aed40e056d4edc57259ec` (`Wire fail-closed live scheduler into service startup (#104)`).
- Deployment completed at 2026-12-31 02:19:10 UTC. Build and deploy events succeeded.
- Service health-check requests returned HTTP 200. No Render warning/error-level logs were returned for 2026-12-31 00:00–03:20 UTC.
- A separate app/request-log query for 02:40:10–03:14 UTC returned five entries at 02:40:10 UTC (health checks plus the final collector-cycle logs) and no later entries through 03:14 UTC. The Render control plane still reports the deploy live and service not suspended. Treat the absence of later logs as an observability/freshness gap, not proof the process is healthy or stopped.
- Service configuration: `pip install -r requirements.txt`, `python app.py`, health path `/healthz`, one instance, Free plan. No deployment or restart was initiated during this reconciliation.

## 3. Neon ledger — current persisted counts

These are live counts from the existing `kalshi_ledger` database at the verification cutoff, not estimates.

| Existing table | Rows |
|---|---:|
| `btc_public_collection_runs` | 49 |
| `btc_public_venue_observations` | 196 |
| `btc_reference_benchmark_observations` | 241 |
| `btc_signal_observations` | 262 |
| `btc_paper_fills` | 82 |
| `btc_paper_orders` | 82 |
| `btc_official_market_settlements` | 36,088 |
| `historical_paper_fill_imports` | 79 |
| `btc_chatgpt_reviews` | 87 |

Latest persisted timestamps:
- Independent public collection: 2026-12-31 02:40:00 UTC.
- `OPEN_BTC_USD_MEDIAN` benchmark: 2026-12-31 02:40:00.181 UTC; latest value $50,857.305; quality PASS.
- BTC signal: 2026-12-31 02:40:01.772 UTC.
- Official settlement importer refresh: 2026-12-31 02:34:39.186 UTC.

The public collector's four venue sources are Bitstamp, Coinbase, Gemini, and Kraken. Its benchmark is the project's own `OPEN_BTC_USD_MEDIAN`; it is not CF-BRTI and is not Kalshi settlement data.

## 4. Collection cadence and observed gaps

The existing public collector schedule is UTC minutes :10, :25, :40, and :55. The quarter-hour signal/benchmark collector is a separate data path and must not be conflated with the independent four-venue benchmark.

Verified collection batches from 00:10 through 02:40 UTC:
- Successful, four venues, zero failed venues, quality PASS: 00:10, 00:40, 01:40 (completed late at 01:41:15.850), 01:55, 02:10, 02:25, 02:40.
- No persisted run found for scheduled slots: 00:25, 00:55, 01:10, 01:25, 02:55, 03:10.

At cutoff 03:13:48 UTC, the latest persisted public collection was 02:40 UTC. Do not describe the collector as current or gap-free. Do not fabricate or backfill missed market observations. Investigate scheduler/watchdog timing and use the existing freshness-gated recovery path only; preserve the existing lock and duplicate-slot protection.

Render logs at 02:40 explicitly show both `independent_public_btc_collection` and `btc_quarter_hour_cycle`. This confirms both existing collection paths were running. An older December 30 note in `AUTO_BOT_LEARNED_RULES.md` says startup runs only the independent public collector; that statement conflicts with the deployed commit's logs and must be treated as superseded pending code-level review. Do not disable either collector.

## 5. Model validation — still not validated

Latest recorded validation snapshot:
- Status: `NOT_VALIDATED`.
- Chronological out-of-sample markets: 47 / 500 required.
- Unique qualifying holdout trades: 34 / 100 required.
- Fee/slippage-adjusted P&L: +93 cents.
- Model Brier: 0.1409492695.
- Market-midpoint Brier: 0.1410139894.
- P&L and Brier comparisons are positive, but both sample-size gates fail.

Keep the 500-market and 100-unique-trade requirements. Keep chronological holdout selection, pre-settlement quote timestamps, official settlement labels, fee/slippage accounting, and no-lookahead rules. Historical paper imports and paper fills are not holdout validation evidence.

## 6. Paper and historical ledgers remain distinct

Historical import audit:
- 79 imported records: 45 `Trade` execution records, 32 `Order` / `Filled` status events, one `Deposit`, and one `Credit`.
- The 32 Filled Order rows are status evidence, not additional executions.
- 45 Trade rows retained; exact duplicate source row was not deleted.
- 19 of 45 trades reconciled to official settlements across 7 markets: 10 wins, 9 losses; net realized P&L +$1.10421.
- 26 Trade rows remain unmatched/unsettled; do not assign realized P&L.
- Deposit and credit total $50 and remain funding records, not trading profit.

Simulated paper fills remain in `btc_paper_fills` / `btc_paper_orders`. They are not real exchange executions. Preserve separate record types for Trade fills, Filled Order events, Settlements, deposits, credits, and withdrawals. Never double-count status events as executions.

## 7. Render environment inventory — names only

The service has names for the existing application authentication, Neon/database connections, Demo and Production Kalshi credentials, live scheduler switches, emergency stop, risk caps, and risk acknowledgement variables. The values were not exposed or verified in this audit. Environment-group variables are not included in the service-level name listing.

The listing also contains suspicious extra Demo-key names:
- `KALSHI_DEMO_PRIVATE_KEYb8dd8f2c-43ea-4f2e-9623-43b56c2700d6`
- `kalshi_demo_private_key.pem.`

These may be accidental duplicates or remnants. Do not delete, rename, or overwrite them without checking their purpose and the Secret File configuration in the Render Dashboard. Do not copy secret values into GitHub, Neon review text, or ChatGPT.

Presence of a variable name does not establish its value, validity, or runtime effect. In particular, do not claim the live switches, emergency stop, risk acknowledgement, or monetary caps are set correctly without an authorized value-safe verification.

## 8. Live execution and account access boundary

- Latest signal and paper-cycle logs state `execution_allowed=false` and `real_orders_sent=false`.
- Strategy validation is `NOT_VALIDATED`; sample-size gates remain short.
- The app's Production account reconciliation snapshot explicitly reports account-record access disabled. No Kalshi private account records were read in this reconciliation.
- The deployed code retains fail-closed live execution checks and order-endpoint blocking. A successful research validation would still not independently authorize live orders.
- Keep paper entries separate from live per-order and daily risk controls. The user's requested $0.01–$1,000 range must not be mistaken for the daily risk budget.
- No live orders, cancellations, credentials, emergency-stop changes, risk-setting changes, service changes, or deploys were made in this audit.

## 9. GitHub Actions and open review work

- Latest observed Python checks run: #436, success, commit `8a3679e`.
- Latest observed Render keepalive run: #125, success, commit `8a3679e`, created 02:28:17 UTC.
- The keepalive workflow runs every five minutes and supports manual dispatch. The connected GitHub tool used for this reconciliation did not expose a workflow-dispatch operation; no manual dispatch was claimed or performed.
- Open PR #92: inclusive signal-strength validation boundary tests.
- Other older open PRs remain visible (#61, #40, #34, #19, #11, #1). Review each against current `main` before merging; do not merge stale changes blindly.

## 10. Next actions, in order

1. Investigate the six missing independent collection slots and why the latest keepalive workflow run observed is #125 at 02:28 UTC, while persisted collection stops at 02:40 UTC. Preserve current-slot-only recovery and no-backfill rules.
2. Verify the 03:10 slot and subsequent :25/:40/:55 slots from Neon, not from a scheduler claim or health ping.
3. Investigate duplicate benchmark writes at 02:10, 02:25, and 02:40 using existing source IDs and idempotency behavior; do not delete records.
4. Reconcile current code, README, and `AUTO_BOT_LEARNED_RULES.md`; remove contradictory stale status wording only through a reviewed documentation change.
5. Continue official settlement ingestion and chronological validation until all four research gates pass.
6. Keep app-level account access and live execution fail-closed; do not change secrets, risk limits, or deployment settings as part of a documentation task.

## 11. Shared audit trail

The existing Neon `public.btc_chatgpt_reviews` table is the append-only ChatGPT review/checkpoint store. Latest cross-platform checkpoint before this document: review ID 88, key `cross-platform-project-state-20261231T031132Z`. New reconciliations should use unique keys, record a UTC cutoff, identify source observations, and preserve `research_only=true`, `execution_allowed=false`, and `real_orders_sent=false`.

Render is the live service/collector runtime; Neon is the persisted observation and ledger store; GitHub is the source/control and CI history. These roles are complementary, not interchangeable. This document is a reconciled status snapshot, not a substitute for the live services or database.
