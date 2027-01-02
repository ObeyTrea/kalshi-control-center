# BTC 15-minute Auto-Bot — learned operating rules

Last updated: 2026-12-27 UTC

This is the operating handoff for the existing `kalshi-control-center` application and its Render/Neon collector. It does not authorize live orders, change credentials, alter infrastructure, or create new services.

## Current system

- GitHub repository: `ObeyTrea/kalshi-control-center`.
- Render service: `kalshi-demo-monitor` (Free plan), `https://kalshi-demo-monitor.onrender.com`.
- Validation database: existing Neon project `orange-cake-15947165`, database `kalshi_ledger`.
- Latest deployed main commit at this handoff: `88aeaac11b370f1b0251553639fe2f40bc69a493`.
- The Render in-process collector is scheduled at UTC minutes 10, 25, 40, and 55 (15-minute cadence). The existing GitHub Actions workflow `render-free-keepalive.yml` pings the existing Render service every five minutes and now invokes an authenticated, one-cycle recovery endpoint only when persisted signal/benchmark data is older than 14 minutes. Both paths share a lock and freshness guard to avoid duplicate collection. Recovery captures current source-backed data only; it never backfills missed slots. The separate GitHub Actions workflow named Independent BTC hourly monitor is hourly, not the primary 15-minute collector.
- Keep using these existing resources. Do not create a replacement bot, service, database, or paid Render plan.

## Strategy and signal rules

1. Trade/research series is only `KXBTC15M`.
2. Use the CF Benchmarks BRTI feed as the settlement-aligned BTC input. Coinbase BTC-USD is a separate research benchmark only; it must never be substituted for the Kalshi settlement benchmark or used to qualify a paper trade.
3. The current normal-approximation BRTI model is exploratory, not calibrated, and not validated. Do not describe its output as a proven probability or claim it has a profitable edge.
4. A candidate must have an executable two-sided Kalshi order book and a timestamped quote. One-sided, crossed, invalid, stale, or missing-quote books are HOLD / skip.
5. Require timezone-aware timestamps in causal order: feature-as-of <= quote-observed <= prediction-generated < market settlement. Prediction generation must also be strictly before settlement. Never use retrieval time as a substitute for an exchange quote timestamp.
6. Directional model edge is model YES probability minus market midpoint for YES, and the inverse for NO. A 1–999 signal-strength score is only a linear ranking scale; it is not a percentage, confidence probability, or expected return.

## Paper-entry percentage-edge rule

- Eligibility is based on the **directional model-minus-market edge expressed in percentage points**, not on the integer signal-strength ranking score.
- Require the directional edge to be **1% through 999%, inclusive**. The lower and upper endpoints qualify; values below 1% or above 999% do not.
- For YES, directional edge is `model_yes_probability - market_midpoint_probability`. For NO, it is the inverse. Convert the positive directional difference to percentage points by multiplying the decimal probability difference by 100.
- Keep `signal_strength_score` as a separate 1–999 ranking/provenance field only. It is not a percentage, confidence probability, expected return, or entry threshold.
- Require the recorded candidate side to agree with the model's directional edge, a causal timestamp chain, a trusted executable Kalshi orderbook quote, and sufficient ask depth.
- One paper entry per qualifying market; never create multiple entries for overlapping bands or duplicate an unsettled market.
- Preserve values actually recorded at prediction time. Never retroactively assign eligibility or scores to historical observations that lack the required source fields.

## Paper ledger and risk

- Paper total all-in cost cap: $1,000 per trade, including contract cost, estimated fees, and slippage. This is a ceiling, not a target stake.
- Paper daily worst-case loss limit: $100, including open paper exposure and realized P&L under the existing engine's calculation.
- The automated validation entry remains one contract per qualifying market; do not turn the $1,000 cap into an automatic order size.
- Continue tracking fees and slippage (current assumptions: 7% fee formula and 1 cent slippage per contract).
- Restore and persist the paper ledger through the existing Neon-backed store. Do not reset, erase, reconstruct, or fabricate historical entries.
- Count a paper trade only when the timestamped prediction and executable quote were persisted before settlement, a valid paper entry was recorded, fees/slippage were included, and the official Kalshi settlement was later joined and applied. Never count unsettled positions or ordinary snapshots as completed trades.

## Validation and finish line

- Preserve chronological holdout evaluation; do not randomly shuffle or leak future outcomes into model features.
- Research acceptance targets remain at least 500 out-of-sample holdout markets and at least 100 qualifying, unique holdout paper trades, positive fee/slippage-adjusted net P&L, and a model Brier score lower than the market-midpoint baseline.
- These are validation gates, not permissions for real orders. A pass still does not enable live trading.
- Report the model and market Brier scores side by side. Lower is better.
- The validation evaluator must use the same raw directional edge thresholds as the paper automation, while deducting fees and slippage from realized net P&L. Do not apply fees twice by subtracting them from the edge threshold and then from P&L again.
- Validation rows must have official settlement labels, a pre-settlement prediction, and a valid quote timestamp. Exclude rows with missing or late quote timestamps.
- Report tier counts separately from unique paper-trade count so overlapping tiers never inflate the trade total.

## ChatGPT collaboration and shared records

- The shared read-only status endpoint is `GET /api/btc/connected-status` (authenticated). It joins the latest persisted BTC signal, paper orders/fills and their source-observation match, and actual-account history sync coverage into one audit response.
- Paper orders are linked to their source observation by the same market ticker and a generated/created timestamp difference of at most two seconds. Unmatched orders are reported; they are never silently attributed to a signal.
- The endpoint uses a read-only database transaction. It does not create observations, paper orders/fills, account records, or settlements.
- Render's Auto-Bot remains the authoritative writer for timestamped market observations, CF-BRTI benchmark snapshots, paper-trade lifecycle, and official Kalshi settlement joins.
- The same Neon `kalshi_ledger` database contains `public.btc_chatgpt_reviews`, an append-only research annotation table for ChatGPT reviews.
- Each ChatGPT review must use a unique `review_key`, cite the source observation IDs and/or observation cutoff, and separate factual findings from proposed follow-up research.
- ChatGPT reviews are supplemental analysis only. They must never update or delete raw observations, predictions, paper trades, fees, fills, or official settlements.
- The Auto-Bot does not automatically promote ChatGPT suggestions into strategy or execution rules. Any strategy change must be separately tested, reviewed, and merged.
- ChatGPT is not a persistent background process. It reads and records reviews when a ChatGPT session is active; Render collection continues independently on its existing schedule.
- Every review must retain `execution_allowed=false` and `real_orders_sent=false`.

## Account reconciliation

- `GET /api/account/reconciliation` is authenticated and read-only.
- Compare actual Kalshi Production positions with the separate paper ledger; flag ticker overlap for review.
- Never net quantities or P&L across the two books.
- Reconciliation must not submit/cancel orders or write to the paper ledger. If account pagination or paper history is incomplete, report coverage as incomplete.
- A 100-event first page is not complete portfolio coverage; follow pagination and account for historical/archive coverage before claiming complete reconciliation.

## Hard safety boundaries

- Production live-order switch stays disabled.
- Emergency stop stays active.
- No real orders, cancels, or execution authorization from the research collector.
- Do not change Production risk environment caps as a side effect of paper-ledger updates. The existing Production guard values are separate from the paper limits.
- Never put API keys, private keys, passwords, or secret values in source control, logs, or chat.
- No service restarts, redeployments, database resets, or paid-plan upgrades without separate explicit approval.

## Latest verified research snapshot

At the first successful Render deployment of commit `88aeaac` on 2026-12-27 UTC:

- Render became live and `/healthz` returned HTTP 200.
- Existing Neon storage was connected and official settlement import reported 35,788 official KXBTC15M outcomes.
- The refreshed validation report showed 77 observations, 60 labeled markets, 15 chronological holdout markets, and 0 qualifying holdout trades.
- Model Brier: 0.079241124. Market-midpoint Brier: 0.0776114. The model was worse than the baseline.
- All four validation gates remained false: 500 holdout markets, 100 qualifying trades, positive net P&L, and better-than-market Brier score.
- Paper ledger remained empty at the last verified aggregate check. Do not treat the timestamped candidate observations as completed trades.

This snapshot is historical and must be refreshed from Neon/Render before being presented as current.

## Operational reporting

Every report should state: collection timestamp, market ticker, prediction timestamp, quote timestamp, settlement time, directional edge, all qualifying tiers, executable ask, estimated fee/slippage, paper ledger result, official settlement result, and whether the row is eligible for the holdout. If any required field is missing, say why it was skipped. Always include `execution_allowed=false` and `real_orders_sent=false` in research collector outputs.


## 2026-12-30 safety repair (supersedes earlier collector/recovery notes)

- Live order all-in ceiling: $1,000 (100,000 cents), including estimated fees and slippage.
- Daily risk budget: $100 (10,000 cents) of worst-case committed all-in exposure, reserved atomically against the UTC day with a 15-minute carryover across UTC midnight for IOC BTC 15-minute exposure. This is not measured realized P&L; account/fill/settlement reads remain prohibited.
- Any order above the remaining daily budget is rejected even when below the $1,000 per-order ceiling.
- No permanent lifetime committed cap is applied. Unresolved reservations remain charged to their original UTC day and are never automatically released.
- Render startup runs the independent public BTC collector and the CF-BRTI validation observer at UTC :10, :25, :40, :55. The CF-BRTI observer reads only public KXBTC15M market/order-book snapshots and the CF-BRTI feed needed for research; it does not read private account records. Private account, order, fill, and position access; Demo workflows; and automatic live-order scheduling remain disabled. Official public settlement archive ingestion is separate and remains read-only.
- Exchange-read, Demo-order, live-order, cancellation, market, and manual recovery endpoints fail closed with HTTP 423. No Kalshi account or market records may be accessed without new explicit authorization.
- Live execution remains disabled. These risk-limit changes do not authorize trading.
