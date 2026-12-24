# Kalshi Demo Monitor

A minimal, read-only monitor for Kalshi's demo market-data API.

## Safety scope
- Uses only the public demo market-data host: `external-api.demo.kalshi.co`.
- Contains no production API URL, account credentials, private keys, or order-submission endpoint.
- Does not place demo or real-money orders.
- Automation is deliberately OFF until a strategy, permissions, risk policy, and execution requirements are explicitly configured.

## Run locally
```bash
python app.py
```
Then open http://localhost:10000.

## Render
- Runtime: Python
- Build command: `pip install -r requirements.txt`
- Start command: `python app.py`
- Health check: `/healthz`

This is a deployment-ready diagnostic baseline, not a trading bot. A separate, explicit implementation and testing step is required before any automated order execution.
