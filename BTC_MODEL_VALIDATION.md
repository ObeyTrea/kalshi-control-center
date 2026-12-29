# BTC 15-minute model validation

The validation dataset is the existing append-only Neon `btc_signal_observations` ledger. This workflow evaluates persisted, point-in-time CF-BRTI predictions against official settlement labels. It does not fetch Kalshi account records, submit orders, or authorize live execution.

## Observation eligibility

A validation row must have:
- `settlement_source = KALSHI_OFFICIAL` and a YES/NO official outcome.
- `settlement_data_source = CF_BRTI`.
- A timezone-aware causal timestamp chain: `feature_asof_utc <= quote_observed_at_utc <= generated_at_utc < settlement_time_utc`.
- Valid YES and NO executable asks between $0.01 and $0.99.
- For a qualifying simulated trade, a source-backed orderbook snapshot from `KALSHI_PUBLIC_ORDERBOOK`, observed no later than prediction generation and with at least one contract of ask depth on the selected side.

## Stable one-observation-per-market rule

A market can have multiple immutable signal observations. Validation selects the **earliest eligible pre-settlement observation for each market**, ordered by `generated_at_utc ASC`. Later observations cannot replace that market's original validation decision. The selected unique markets are then ordered chronologically by settlement time; the first 70% are reserved as the chronological development/training segment and the final 30% are the holdout period. The validation routine evaluates already-persisted model probabilities; it does not fit a new model during this evaluation.

This selection rule is intended to make holdout membership and qualifying-trade counts stable as additional later snapshots are appended. It must not be changed without versioning the validation protocol and reporting results under both protocols.

## Paper-entry simulation

- Directional model edge eligibility is **1% through 999%, inclusive**, expressed in percentage points. This is separate from the persisted integer signal-strength score, which is provenance metadata (1–999), not the edge threshold.
- The candidate side must be the side recorded at prediction time; validation never retroactively promotes a non-candidate.
- The simulation uses one contract at the recorded ask, the 7% taker-fee formula rounded up to cents, and the configured one-cent slippage assumption.
- The existing paper per-trade total-cost ceiling and daily paper loss limit remain unchanged.

## Strict out-of-sample gates

The result is `PASS` only when all of the following are true:
1. At least 500 chronological holdout markets.
2. At least 100 unique qualifying holdout trades.
3. Positive fee- and slippage-adjusted P&L.
4. Model Brier score better than the market-midpoint baseline.

Otherwise the result is `NOT_VALIDATED`. Passing these research gates would still not authorize live orders. Production account-record authentication and a complete YES/NO order, fill, cancellation, settlement, and restart lifecycle remain separate requirements.

## Operational safeguards

- No synthetic or backfilled observations, predictions, fills, or settlements.
- Preserve raw source history and timestamps.
- Keep actual account records separate from paper trading.
- Keep live trading disabled.
