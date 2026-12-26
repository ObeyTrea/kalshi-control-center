# Independent BTC reference benchmark

## Definition

The application can construct `OPEN_BTC_USD_MEDIAN`, version `1.0.0`, as an equal-weight median of available public BTC/USD spot snapshots from Coinbase Exchange, Kraken, Bitstamp, and Gemini. It records venue prices, retrieval timestamps, Coinbase's source timestamp when provided, venue count, and cross-venue dispersion.

This is an original research reference, **not CF-BRTI**, not a licensed benchmark, not a Kalshi settlement value, and not a replacement for the exact settlement source and rules in any KXBTC15M contract. A median of spot snapshots is not equivalent to a benchmark calculated under a formal index methodology.

## Quality controls

- At least two independent venues must return valid positive finite prices.
- Coinbase ticker timestamps older than three minutes or more than 30 seconds in the future are rejected.
- Cross-venue high-to-low dispersion must be no more than 75 basis points for `quality_status=PASS`.
- Wider dispersion returns `DEGRADED` and `usable_for_research=false`.
- Missing sources are recorded by exception class only; no credentials or response bodies are logged.
- Every response sets `execution_allowed=false` and `real_orders_sent=false`.

## Persistence and endpoint

The protected endpoint `GET /api/btc/reference-benchmark` builds a fresh snapshot and attempts to persist it to the existing `LIVE_RISK_DB` PostgreSQL database in `btc_reference_benchmark_observations`. It reports whether persistence succeeded. Database absence does not create fake observations or labels.

## Validation boundaries

This benchmark has no historical replay dataset, no settlement labels, no calibrated probabilities, and no demonstrated predictive edge. It may be used to compare independent spot feeds and monitor data quality only. Do not use it to label historical Kalshi outcomes or infer official settlement prices. Live and Demo order workflows are unchanged.
