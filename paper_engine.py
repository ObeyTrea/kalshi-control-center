"""Local-only paper execution engine. Never connects to Kalshi or submits orders."""
import json
import os
import sqlite3
import time
from dataclasses import dataclass

DB_PATH = os.environ.get("PAPER_DB_PATH", "paper_trades.sqlite3")
MAX_TRADE_COST_CENTS = 50
MAX_DAILY_LOSS_CENTS = 200

@dataclass(frozen=True)
class PaperOrder:
    ticker: str
    side: str
    price_cents: int
    quantity: int = 1

class PaperEngine:
    def __init__(self, db_path=DB_PATH):
        self.db_path = db_path
        with self._db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker TEXT NOT NULL, side TEXT NOT NULL,
                price_cents INTEGER NOT NULL, quantity INTEGER NOT NULL,
                cost_cents INTEGER NOT NULL, created_at INTEGER NOT NULL,
                settled INTEGER NOT NULL DEFAULT 0, pnl_cents INTEGER NOT NULL DEFAULT 0
            )""")

    def _db(self):
        return sqlite3.connect(self.db_path)

    def place(self, order: PaperOrder):
        if not order.ticker or len(order.ticker) > 100:
            raise ValueError("Invalid ticker")
        if order.side not in ("yes", "no"):
            raise ValueError("Side must be yes or no")
        if not isinstance(order.price_cents, int) or not 1 <= order.price_cents <= 99:
            raise ValueError("Price must be an integer from 1 to 99 cents")
        if not isinstance(order.quantity, int) or not 1 <= order.quantity <= 50:
            raise ValueError("Quantity must be an integer from 1 to 50")
        cost = order.price_cents * order.quantity
        if cost > MAX_TRADE_COST_CENTS:
            raise ValueError("Paper trade exceeds 50-cent cost cap")
        now = int(time.time())
        with self._db() as db:
            today_start = now - (now % 86400)
            daily = db.execute(
                "SELECT COALESCE(SUM(pnl_cents),0) FROM trades WHERE created_at >= ?",
                (today_start,)
            ).fetchone()[0]
            if daily <= -MAX_DAILY_LOSS_CENTS:
                raise ValueError("Daily paper-loss stop reached")
            existing = db.execute(
                "SELECT 1 FROM trades WHERE ticker=? AND settled=0 LIMIT 1",
                (order.ticker,)
            ).fetchone()
            if existing:
                raise ValueError("An unsettled paper position already exists for this ticker")
            db.execute(
                "INSERT INTO trades(ticker,side,price_cents,quantity,cost_cents,created_at) VALUES(?,?,?,?,?,?)",
                (order.ticker, order.side, order.price_cents, order.quantity, cost, now)
            )
        return {"status":"paper_filled","ticker":order.ticker,"side":order.side,
                "quantity":order.quantity,"cost_cents":cost,"real_order_sent":False}

    def settle(self, ticker, outcome):
        if outcome not in ("yes", "no"):
            raise ValueError("Outcome must be yes or no")
        with self._db() as db:
            row = db.execute(
                "SELECT id,side,price_cents,quantity FROM trades WHERE ticker=? AND settled=0",
                (ticker,)
            ).fetchone()
            if not row:
                raise ValueError("No unsettled paper position found")
            trade_id, side, price, qty = row
            won = side == outcome
            pnl = (100 - price) * qty if won else -price * qty
            db.execute("UPDATE trades SET settled=1,pnl_cents=? WHERE id=?", (pnl,trade_id))
        return {"ticker":ticker,"pnl_cents":pnl,"settled":True,"real_order_sent":False}

    def status(self):
        with self._db() as db:
            total, open_count = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(CASE WHEN settled=0 THEN 1 ELSE 0 END),0) FROM trades"
            ).fetchone()
            pnl = db.execute("SELECT COALESCE(SUM(pnl_cents),0) FROM trades").fetchone()[0]
        return {"paper_trades":total,"open_positions":open_count,"real_order_sent":False,
                "real_trading_enabled":False,"realized_pnl_cents":pnl}

if __name__ == "__main__":
    print(json.dumps(PaperEngine().status(), indent=2))
