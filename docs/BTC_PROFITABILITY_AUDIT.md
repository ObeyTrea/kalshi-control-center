# Strict BTC 15-minute profitability audit

Run:

```bash
python btc_profitability_audit.py --input /path/to/oos_predictions.csv
```

The CSV must contain one row per unique KXBTC15M market with:
`market_ticker,data_source,feature_asof_utc,decision_time_utc,settlement_time_utc,brti_open_avg,brti_close_avg,yes_ask,no_ask,model_probability`.

The labels are derived only from the official CF-BRTI opening and closing averages. Features must be timestamped no later than the decision time. Probabilities must be produced out of sample; the audit cannot independently prove the model-training process.

The audit uses a chronological 70/30 split, recorded executable asks, an estimated general Kalshi taker fee rounded up to cents, and a 7 percentage-point minimum net edge. It reports holdout Brier score against the holdout prevalence baseline and net P&L. A stricter PASS additionally requires at least 500 holdout markets, 100 qualifying trades, 20 distinct UTC trading days, and a positive 2.5th percentile from a 5,000-repetition UTC-day block bootstrap.

A PASS is research evidence only. It does not enable live orders. Quote executability, CF-BRTI licensing/provenance, contract alignment, latency, queue priority, slippage, and future regime changes require independent verification.
