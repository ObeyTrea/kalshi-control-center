"""Local-only paper engine. It never calls Kalshi order endpoints."""
import json
import os
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone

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
                settled INTEGER NOT NULL DEFAULT 0, pnl_cents INTEGER NOT NULL DEFAULT 0,
                settled_at INTEGER
            )""")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(trades)")}
            if "settled_at" not in columns:
                db.execute("ALTER TABLE trades ADD COLUMN settled_at INTEGER")

    def _db(self):
        db = sqlite3.connect(self.db_path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def _today_start(self, now):
        return now - (now % 86400)

    def _daily_totals(self, db, start):
        # Open exposure carries across midnight; realized P/L belongs to the
        # day it was settled, not the day the position was opened.
        return db.execute(
            """SELECT
                 COALESCE((SELECT SUM(pnl_cents) FROM trades
                           WHERE settled=1 AND COALESCE(settled_at,created_at) >= ?),0) AS realized,
                 COALESCE((SELECT SUM(cost_cents) FROM trades
                           WHERE settled=0),0) AS open_risk""",
            (start,)
        ).fetchone()

    def place(self, order: PaperOrder):
        if not isinstance(order.ticker, str) or not order.ticker.strip() or len(order.ticker) > 100:
            raise ValueError("Invalid ticker")
        ticker = order.ticker.strip()
        if order.side not in ("yes", "no"):
            raise ValueError("Side must be yes or no")
        if type(order.price_cents) is not int or not 1 <= order.price_cents <= 99:
            raise ValueError("Price must be an integer from 1 to 99 cents")
        if type(order.quantity) is not int or not 1 <= order.quantity <= 50:
            raise ValueError("Quantity must be an integer from 1 to 50")
        cost = order.price_cents * order.quantity
        if cost > MAX_TRADE_COST_CENTS:
            raise ValueError("Paper trade exceeds the 50-cent total-cost cap")
        now = int(time.time())
        today_start = self._today_start(now)
        with self._db() as db:
            existing = db.execute(
                "SELECT 1 FROM trades WHERE ticker=? AND settled=0 LIMIT 1", (ticker,)
            ).fetchone()
            if existing:
                raise ValueError("An unsettled paper position already exists for this ticker")
            daily = self._daily_totals(db, today_start)
            worst_case_after = int(daily["realized"]) - int(daily["open_risk"]) - cost
            if worst_case_after < -MAX_DAILY_LOSS_CENTS:
                raise ValueError("Trade blocked: it could put today's paper loss beyond the $2.00 daily cap")
            cur = db.execute(
                "INSERT INTO trades(ticker,side,price_cents,quantity,cost_cents,created_at) VALUES(?,?,?,?,?,?)",
                (ticker, order.side, order.price_cents, order.quantity, cost, now)
            )
            trade_id = cur.lastrowid
        return {"status":"paper_filled","id":trade_id,"ticker":ticker,"side":order.side,
                "quantity":order.quantity,"price_cents":order.price_cents,
                "cost_cents":cost,"real_order_sent":False}

    def settle(self, ticker, outcome):
        if outcome not in ("yes", "no"):
            raise ValueError("Outcome must be yes or no")
        now = int(time.time())
        with self._db() as db:
            row = db.execute(
                "SELECT id,side,price_cents,quantity FROM trades WHERE ticker=? AND settled=0 ORDER BY id LIMIT 1",
                (ticker,)
            ).fetchone()
            if not row:
                raise ValueError("No unsettled paper position found")
            won = row["side"] == outcome
            pnl = (100 - row["price_cents"]) * row["quantity"] if won else -row["price_cents"] * row["quantity"]
            db.execute("UPDATE trades SET settled=1,pnl_cents=?,settled_at=? WHERE id=?", (pnl,now,row["id"]))
        return {"ticker":ticker,"pnl_cents":pnl,"settled":True,"real_order_sent":False}

    def status(self):
        now = int(time.time())
        start = self._today_start(now)
        with self._db() as db:
            total = db.execute("SELECT COUNT(*) AS n FROM trades").fetchone()["n"]
            opened = db.execute("SELECT COUNT(*) AS n FROM trades WHERE settled=0").fetchone()["n"]
            all_pnl = db.execute("SELECT COALESCE(SUM(pnl_cents),0) AS n FROM trades WHERE settled=1").fetchone()["n"]
            daily = self._daily_totals(db, start)
            history = db.execute(
                "SELECT id,ticker,side,price_cents,quantity,cost_cents,created_at,settled,pnl_cents FROM trades ORDER BY id DESC LIMIT 50"
            ).fetchall()
        realized_today = int(daily["realized"])
        open_risk = int(daily["open_risk"])
        worst_case = realized_today - open_risk
        return {
            "paper_trades":total,"open_positions":opened,
            "realized_pnl_cents":int(all_pnl),
            "daily_realized_pnl_cents":realized_today,
            "daily_open_risk_cents":open_risk,
            "daily_worst_case_pnl_cents":worst_case,
            "daily_loss_cap_cents":MAX_DAILY_LOSS_CENTS,
            "daily_stop_active":worst_case <= -MAX_DAILY_LOSS_CENTS,
            "max_trade_cost_cents":MAX_TRADE_COST_CENTS,
            "real_order_sent":False,"real_trading_enabled":False,
            "history":[{
                "id":r["id"],"ticker":r["ticker"],"side":r["side"],
                "price_cents":r["price_cents"],"quantity":r["quantity"],
                "cost_cents":r["cost_cents"],
                "created_at":datetime.fromtimestamp(r["created_at"],timezone.utc).isoformat(),
                "settled":bool(r["settled"]),"pnl_cents":r["pnl_cents"]
            } for r in history]
        }

if __name__ == "__main__":
    print(json.dumps(PaperEngine().status(), indent=2))
