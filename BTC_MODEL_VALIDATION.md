# BTC 15-minute model validation dataset

The production-readiness flag must remain false until a real, point-in-time CF Benchmarks BRTI dataset passes the out-of-sample gates. Coinbase spot is not an acceptable settlement label or substitute.

## Required CSV

One row per unique KXBTC15M market. Features must be captured at a pre-set decision timestamp (e.g. a fixed 5-minute-to-close decision point); the official BRTI averages and settlement timestamp are joined only after settlement.

Required columns:

`market_ticker,data_source,feature_asof_utc,decision_time_utc,settlement_time_utc,brti_open_avg,brti_close_avg,yes_ask,no_ask,ret_1m,ret_3m,ret_5m,vol_5m,book_imbalance,seconds_left,spot_vs_open_bps`

- `data_source` must be `CF_BRTI`.
- All timestamps must be timezone-aware ISO-8601.
- `feature_asof_utc` must be at or before `decision_time_utc`; decision time must precede settlement.
- `brti_open_avg` and `brti_close_avg` are the exact opening and closing reference averages used by the corresponding Kalshi contract. Tied averages are excluded.
- `yes_ask` and `no_ask` are executable asks at the decision time, in dollars from 0.01 to 0.99.
- Returns, volatility, order-book imbalance and spot-vs-open are calculated strictly from information available by feature_asof_utc.
- Do not synthesize missing BRTI data or use future candles.

## Run

```bash
python btc_model.py --input /path/to/cf_brti_kxbtc15m.csv
```

The model is a dependency-free L2 logistic regression. Scaling is fit only on the training segment. The split is chronological (default 70% train / 30% holdout). The report includes holdout accuracy, Brier score vs a constant-prevalence baseline, log loss, AUC, and a one-contract YES/NO simulation using the recorded asks, 7% general taker-fee formula rounded up to cents, and a 7-percentage-point net-edge threshold.

## Strict validation gates

A result is `PASS` only when the holdout contains at least 500 markets, at least 100 qualifying executable simulated trades, positive fee-inclusive net P&L, and Brier score better than the constant-prevalence baseline. Anything else is `NOT_VALIDATED`. Passing is a research gate, not a guarantee or authorization to trade. Repeat walk-forward validation over multiple market regimes and independently verify data licensing, contract settlement alignment, executable quotes, latency, and slippage before considering any deployment.

This script does not connect to Kalshi, submit orders, or enable live trading.
