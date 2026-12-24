# Kalshi Demo Monitor + Paper Engine

Read-only demo market monitor plus a local SQLite paper-execution engine.

## Safety boundary
- Market reads use Kalshi's dedicated demo read API host only.
- Paper orders are local SQLite records; no Kalshi order endpoint is called.
- No production API host, account private key, or live order permission is present.
- Per-paper-trade cost is capped at 50 cents; daily realized paper loss stop is 2 dollars.
- Duplicate unsettled positions per ticker are blocked.
- Live trading is not implemented or enabled.

## Run
```bash
python app.py
```
Open http://localhost:10000. Health endpoint: /healthz.

## Paper engine
```python
from paper_engine import PaperEngine, PaperOrder
engine = PaperEngine()
engine.place(PaperOrder("DEMO-TICKER", "yes", 25, 2))
print(engine.status())
```
Settlement is deliberately explicit: call `engine.settle(ticker, "yes" or "no")` after independently determining the outcome.

## Render
Python; build: `pip install -r requirements.txt`; start: `python app.py`; health check: `/healthz`.

This is not yet a strategy-driven unattended trading bot. Automated strategy signals, data validation, position sizing, scheduled evaluation, and demo API order execution would require a separate design and end-to-end demo-account tests. No credentials are needed for this paper-only mode.
