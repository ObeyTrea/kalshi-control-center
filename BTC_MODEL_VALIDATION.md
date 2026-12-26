# BTC 15-minute model validation dataset

The production-readiness flag must remain false until CF Benchmarks has explicitly authorized the intended use of BRTI data in this bot, the account has the required API and historical-data entitlements, and a real point-in-time dataset passes out-of-sample validation.

## Licensing gate — required before data collection

CF Benchmarks' API requires licensed credentials. Its terms separately restrict use of benchmark data to create, calculate, maintain, support, or develop financial instruments, products, or services without express written consent. The operator must obtain written permission that explicitly covers this automated BTC prediction/trading use before collecting or using BRTI for model development or trading.

Historical access additionally requires the `STREAM_HISTORICAL_VALUES` permission for BRTI. API credentials alone do not establish either permission.

The live read-only client now uses the official CF Benchmarks REST endpoint and Basic authentication. It fails closed unless all of these Render environment variables are configured:
- `CF_BENCHMARKS_USERNAME`
- `CF_BENCHMARKS_API_KEY`
- `CF_BENCHMARKS_WRITTEN_PERMISSION_CONFIRMED=true` (set only after written permission has actually been granted)

Do not put credentials in GitHub, source files, logs, or chat. The historical dataset builder must not be run until historical-data entitlement and permitted use are confirmed.

## Required CSV

One row per unique KXBTC15M market. Features must be captured at a pre-set decision timestamp (e.g. a fixed 5-minute-to-close decision point); official BRTI averages and settlement timestamps are joined only after settlement.

Required columns:

`market_ticker,data_source,feature_asof_utc,decision_time_utc,settlement_time_utc,brti_open_avg,brti_close_avg,yes_ask,no_ask,ret_1m,ret_3m,ret_5m,vol_5m,book_imbalance,seconds_left,spot_vs_open_bps`

- `data_source` must be `CF_BRTI`.
- All timestamps must be timezone-aware ISO-8601.
- `feature_asof_utc` must be at or before `decision_time_utc`; decision time must precede settlement.
- `brti_open_avg` and `brti_close_avg` must be the exact opening and closing reference averages used by the corresponding Kalshi contract. Tied averages are excluded.
- `yes_ask` and `no_ask` are executable asks at the decision time, in dollars from 0.01 to 0.99.
- Returns, volatility, order-book imbalance and spot-vs-open are calculated strictly from information available by feature_asof_utc.
- Do not synthesize missing BRTI data or use future candles.

## Run

```bash
python btc_model.py --input /path/to/cf_brti_kxbtc15m.csv
```

The model is a dependency-free L2 logistic regression. Scaling is fit only on the training segment. The split is chronological (default 70% train / 30% holdout). The report includes holdout accuracy, Brier score vs a constant-prevalence baseline, log loss, AUC, and a one-contract YES/NO simulation using recorded asks, fee assumptions, and a net-edge threshold.

## Strict validation gates

A result is `PASS` only when the holdout contains at least 500 markets, at least 100 qualifying executable simulated trades, positive fee-inclusive net P&L, and Brier score better than the constant-prevalence baseline. Anything else is `NOT_VALIDATED`. Passing is a research gate, not a guarantee or authorization to trade. Repeat walk-forward validation over multiple market regimes and independently verify licensing, contract settlement alignment, executable quotes, latency, and slippage before considering deployment.

This script does not connect to Kalshi, submit orders, or enable live trading.
