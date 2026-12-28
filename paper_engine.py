"""Local-only paper engine. It never calls Kalshi order endpoints."""
import json
import os
import sqlite3
import time
import psycopg
from dataclasses import dataclass
from datetime import datetime, timezone

DB_PATH = os.environ.get("PAPER_DB_PATH", "paper_trades.sqlite3")
MAX_TRADE_COST_CENTS = 100000
MAX_DAILY_LOSS_CENTS = 10000

@dataclass(frozen=True)
class PaperOrder:
    ticker: str
    side: str
    price_cents: int
    quantity: int = 1
    fee_cents: int = 0
    slippage_cents: int = 0

class PaperEngine:
    def __init__(self, db_path=DB_PATH, database_url=None):
        self.db_path = db_path
        self.database_url = (database_url or os.environ.get("BTC_VALIDATION_DB", "") or os.environ.get("LIVE_RISK_DB", "")).strip()
        self.source_store = os.environ.get("PAPER_SOURCE_ID", "kalshi-demo-monitor")
        with self._db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker TEXT NOT NULL, side TEXT NOT NULL,
                price_cents INTEGER NOT NULL, quantity INTEGER NOT NULL,
                cost_cents INTEGER NOT NULL, created_at INTEGER NOT NULL,
                settled INTEGER NOT NULL DEFAULT 0, pnl_cents INTEGER NOT NULL DEFAULT 0,
                settled_at INTEGER,
                fee_cents INTEGER NOT NULL DEFAULT 0,
                slippage_cents INTEGER NOT NULL DEFAULT 0
            )""")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(trades)")}
            if "settled_at" not in columns:
                db.execute("ALTER TABLE trades ADD COLUMN settled_at INTEGER")
            if "fee_cents" not in columns:
                db.execute("ALTER TABLE trades ADD COLUMN fee_cents INTEGER NOT NULL DEFAULT 0")
            if "slippage_cents" not in columns:
                db.execute("ALTER TABLE trades ADD COLUMN slippage_cents INTEGER NOT NULL DEFAULT 0")
        if self.database_url:
            self._ensure_neon_ledger()
            self.restore_from_neon()
            self.sync_to_neon()


    def _neon_connect(self):
        if not self.database_url.startswith(("postgres://", "postgresql://")):
            raise RuntimeError("LIVE_RISK_DB must be a PostgreSQL URL for durable paper storage")
        return psycopg.connect(self.database_url)

    def _ensure_neon_ledger(self):
        with self._neon_connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS paper_trade_ledger (
                source_store TEXT NOT NULL,
                local_trade_id BIGINT NOT NULL,
                ticker TEXT NOT NULL,
                side TEXT NOT NULL,
                price_cents INTEGER NOT NULL,
                quantity INTEGER NOT NULL,
                cost_cents INTEGER NOT NULL,
                created_at TIMESTAMPTZ NOT NULL,
                settled BOOLEAN NOT NULL DEFAULT FALSE,
                pnl_cents INTEGER NOT NULL DEFAULT 0,
                settled_at TIMESTAMPTZ,
                mirrored_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (source_store, local_trade_id)
            )""")
            db.execute("ALTER TABLE paper_trade_ledger ADD COLUMN IF NOT EXISTS fee_cents INTEGER NOT NULL DEFAULT 0")
            db.execute("ALTER TABLE paper_trade_ledger ADD COLUMN IF NOT EXISTS slippage_cents INTEGER NOT NULL DEFAULT 0")
            db.execute("ALTER TABLE paper_trade_ledger ADD COLUMN IF NOT EXISTS contract_cost_cents INTEGER NOT NULL DEFAULT 0")

    def _mirror_trade(self, row):
        created = datetime.fromtimestamp(row["created_at"], timezone.utc)
        settled_at = (datetime.fromtimestamp(row["settled_at"], timezone.utc)
                      if row["settled_at"] else None)
        with self._neon_connect() as db:
            db.execute("""INSERT INTO paper_trade_ledger
                (source_store, local_trade_id, ticker, side, price_cents,
                 quantity, cost_cents, created_at, settled, pnl_cents, settled_at,
                 fee_cents, slippage_cents, contract_cost_cents, mirrored_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW())
                ON CONFLICT (source_store, local_trade_id) DO UPDATE SET
                 ticker=EXCLUDED.ticker, side=EXCLUDED.side,
                 price_cents=EXCLUDED.price_cents, quantity=EXCLUDED.quantity,
                 cost_cents=EXCLUDED.cost_cents, created_at=EXCLUDED.created_at,
                 settled=EXCLUDED.settled, pnl_cents=EXCLUDED.pnl_cents,
                 settled_at=EXCLUDED.settled_at, fee_cents=EXCLUDED.fee_cents,
                 slippage_cents=EXCLUDED.slippage_cents,
                 contract_cost_cents=EXCLUDED.contract_cost_cents, mirrored_at=NOW()""",
                (self.source_store, row["id"], row["ticker"], row["side"],
                 row["price_cents"], row["quantity"], row["cost_cents"],
                 created, bool(row["settled"]), row["pnl_cents"], settled_at,
                 row["fee_cents"], row["slippage_cents"],
                 row["price_cents"] * row["quantity"]))

    def restore_from_neon(self):
        """Restore the durable Neon paper ledger into the local engine after a restart."""
        if not self.database_url:
            return {"status": "local_only", "restored": 0}
        with self._neon_connect() as db:
            rows = db.execute("""SELECT local_trade_id, ticker, side, price_cents,
                quantity, cost_cents, created_at, settled, pnl_cents, settled_at,
                fee_cents, slippage_cents FROM paper_trade_ledger
                WHERE source_store=%s ORDER BY local_trade_id""",
                (self.source_store,)).fetchall()
        restored = 0
        with self._db() as local:
            for row in rows:
                created = int(row[6].timestamp())
                settled_at = int(row[9].timestamp()) if row[9] else None
                cur = local.execute("""INSERT INTO trades
                    (id,ticker,side,price_cents,quantity,cost_cents,created_at,
                     settled,pnl_cents,settled_at,fee_cents,slippage_cents)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET
                     ticker=excluded.ticker, side=excluded.side,
                     price_cents=excluded.price_cents, quantity=excluded.quantity,
                     cost_cents=excluded.cost_cents, created_at=excluded.created_at,
                     settled=excluded.settled, pnl_cents=excluded.pnl_cents,
                     settled_at=excluded.settled_at, fee_cents=excluded.fee_cents,
                     slippage_cents=excluded.slippage_cents""",
                    (row[0],row[1],row[2],row[3],row[4],row[5],created,
                     int(row[7]),row[8],settled_at,row[10] or 0,row[11] or 0))
                restored += max(cur.rowcount, 0)
        return {"status": "restored", "restored": restored}

    def sync_to_neon(self):
        """Idempotently migrate every genuine local SQLite paper trade into Neon."""
        if not self.database_url:
            return {"status": "local_only", "synced": 0}
        with self._db() as db:
            rows = db.execute("SELECT * FROM trades ORDER BY id").fetchall()
        for row in rows:
            self._mirror_trade(row)
        return {"status": "synced", "synced": len(rows)}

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
        if type(order.fee_cents) is not int or order.fee_cents < 0:
            raise ValueError("Fee estimate must be a non-negative integer")
        if type(order.slippage_cents) is not int or order.slippage_cents < 0:
            raise ValueError("Slippage estimate must be a non-negative integer")
        contract_cost = order.price_cents * order.quantity
        cost = contract_cost + order.fee_cents + order.slippage_cents
        if cost > MAX_TRADE_COST_CENTS:
            raise ValueError("Paper trade all-in cost including fees and slippage exceeds the $1,000.00 cap")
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
                raise ValueError("Trade blocked: it could put today's paper loss beyond the $100.00 daily cap")
            cur = db.execute(
                "INSERT INTO trades(ticker,side,price_cents,quantity,cost_cents,created_at,fee_cents,slippage_cents) VALUES(?,?,?,?,?,?,?,?)",
                (ticker, order.side, order.price_cents, order.quantity, cost, now, order.fee_cents, order.slippage_cents)
            )
            trade_id = cur.lastrowid
            if self.database_url:
                row = db.execute("SELECT * FROM trades WHERE id=?", (trade_id,)).fetchone()
                try:
                    self._mirror_trade(row)
                except Exception:
                    db.execute("DELETE FROM trades WHERE id=?", (trade_id,))
                    raise
        return {"status":"paper_filled","id":trade_id,"ticker":ticker,"side":order.side,
                "quantity":order.quantity,"price_cents":order.price_cents,
                "cost_cents":cost,"contract_cost_cents":contract_cost,
                "fee_cents":order.fee_cents,"slippage_cents":order.slippage_cents,
                "all_in_cost_cents":cost,"real_order_sent":False}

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
            # Net P/L includes the full reserved all-in cost, not just the contract price.
            total_cost = db.execute("SELECT cost_cents FROM trades WHERE id=?", (row["id"],)).fetchone()[0]
            pnl = (100 * row["quantity"]) - total_cost if won else -total_cost
            db.execute("UPDATE trades SET settled=1,pnl_cents=?,settled_at=? WHERE id=?", (pnl,now,row["id"]))
            if self.database_url:
                updated = db.execute("SELECT * FROM trades WHERE id=?", (row["id"],)).fetchone()
                try:
                    self._mirror_trade(updated)
                except Exception:
                    db.execute("UPDATE trades SET settled=0,pnl_cents=0,settled_at=NULL WHERE id=?", (row["id"],))
                    raise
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
                "SELECT id,ticker,side,price_cents,quantity,cost_cents,created_at,settled,pnl_cents,fee_cents,slippage_cents FROM trades ORDER BY id DESC LIMIT 50"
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
                "fee_cents":r["fee_cents"],"slippage_cents":r["slippage_cents"],
                "all_in_cost_cents":r["cost_cents"],
                "created_at":datetime.fromtimestamp(r["created_at"],timezone.utc).isoformat(),
                "settled":bool(r["settled"]),"pnl_cents":r["pnl_cents"]
            } for r in history]
        }

if __name__ == "__main__":
    print(json.dumps(PaperEngine().status(), indent=2))
