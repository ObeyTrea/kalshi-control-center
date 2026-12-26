# Independent BTC signal (research-only)

This implementation is an original directional indicator using Coinbase Exchange public BTC-USD one-minute candles plus Kalshi's public KXBTC15M market and order-book endpoints.

It is **not** CF-BRTI, does not reproduce the Kalshi settlement benchmark, and does not produce a calibrated probability. It must never be labeled as official settlement data. Coinbase spot is used only as an independent market signal.

## Safeguards
- Rejects stale, malformed, non-finite, and insufficient candle data.
- Uses only candles timestamped at or before the decision.
- Produces UP_BIAS, DOWN_BIAS, or NO_CLEAR_BIAS from a bounded multi-horizon momentum score.
- Always returns NOT_VALIDATED, holdout count 0, execution_allowed=false, and real_orders_sent=false.
- Does not import or invoke any order-placement client.

## Validation required before any execution
Collect a point-in-time dataset containing the Coinbase features, contemporaneous executable Kalshi asks, fees, latency/slippage assumptions, and final Kalshi contract outcomes. Use chronological walk-forward splits with no look-ahead leakage. Require at least 500 untouched holdout markets and 100 qualifying simulated trades, positive fee-inclusive holdout P&L, Brier score better than a prevalence baseline if/when a calibrated probability model is trained, and regime-specific stability. Synthetic unit tests are engineering checks only; they are not evidence of predictive edge.

## Run
`python -m unittest tests.test_independent_btc_model -v`

The app endpoint is read-only: `/api/btc/independent-prediction`.
