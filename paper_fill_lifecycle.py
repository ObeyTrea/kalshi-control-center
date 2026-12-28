"""Auditable, research-only paper order/fill lifecycle.

This module never submits or cancels exchange orders. A fill is recorded only
from a timestamped, ticker-matched executable ask/depth snapshot.
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from dataclasses import dataclass
from typing import Optional

STATUSES = {"SIGNAL", "PENDING", "PARTIALLY_FILLED", "FILLED", "REJECTED", "EXPIRED"}
TERMINAL = {"FILLED", "REJECTED", "EXPIRED"}
MAX_ORDER_COST_CENTS = 100_000
MAX_DAILY_LOSS_CENTS = 10_000


@dataclass(frozen=True)
class ExecutableQuote:
    ticker: str
    captured_at: int
    yes_ask_cents: Optional[int]
    no_ask_cents: Optional[int]
    yes_ask_depth: int
    no_ask_depth: int
    settlement_at: int


class PaperFillLifecycle:
    """Local SQLite event ledger; no network or exchange execution code."""

    def __init__(self, db_path: str = "paper_fills.sqlite3",
                 max_quote_age_seconds: int = 15):
        self.db_path = db_path
        self.max_quote_age_seconds = max_quote_age_seconds
        with self._db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS paper_orders (
                order_id TEXT PRIMARY KEY, ticker TEXT NOT NULL, side TEXT NOT NULL
                    CHECK(side IN ('yes','no')),
                requested_qty INTEGER NOT NULL CHECK(requested_qty > 0),
                filled_qty INTEGER NOT NULL DEFAULT 0 CHECK(filled_qty >= 0),
                status TEXT NOT NULL CHECK(status IN
                    ('SIGNAL','PENDING','PARTIALLY_FILLED','FILLED','REJECTED','EXPIRED')),
                created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
                fee_cents INTEGER NOT NULL DEFAULT 0,
                slippage_cents INTEGER NOT NULL DEFAULT 0,
                rejection_reason TEXT
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS paper_fills (
                fill_id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES paper_orders(order_id),
                ticker TEXT NOT NULL, side TEXT NOT NULL, quote_captured_at INTEGER NOT NULL,
                filled_at INTEGER NOT NULL, price_cents INTEGER NOT NULL,
                quantity INTEGER NOT NULL CHECK(quantity > 0),
                contract_cost_cents INTEGER NOT NULL, fee_cents INTEGER NOT NULL,
                slippage_cents INTEGER NOT NULL, all_in_cost_cents INTEGER NOT NULL,
                quote_json TEXT NOT NULL,
                UNIQUE(order_id, quote_captured_at)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS paper_order_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL,
                prior_status TEXT, new_status TEXT NOT NULL, event_at INTEGER NOT NULL,
                details_json TEXT NOT NULL
            )""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS paper_fills_no_update
                BEFORE UPDATE ON paper_fills BEGIN SELECT RAISE(ABORT,'paper fills are append-only'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS paper_fills_no_delete
                BEFORE DELETE ON paper_fills BEGIN SELECT RAISE(ABORT,'paper fills are append-only'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS paper_events_no_update
                BEFORE UPDATE ON paper_order_events BEGIN SELECT RAISE(ABORT,'paper events are append-only'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS paper_events_no_delete
                BEFORE DELETE ON paper_order_events BEGIN SELECT RAISE(ABORT,'paper events are append-only'); END""")

    def _db(self):
        db = sqlite3.connect(self.db_path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def _event(self, db, order_id, prior, new, now, details):
        db.execute("""INSERT INTO paper_order_events
            (order_id,prior_status,new_status,event_at,details_json)
            VALUES(?,?,?,?,?)""",
            (order_id, prior, new, now, json.dumps(details, sort_keys=True)))

    def create_order(self, ticker: str, side: str, quantity: int,
                     created_at: Optional[int] = None,
                     expires_at: Optional[int] = None,
                     fee_cents: int = 0, slippage_cents: int = 0) -> dict:
        if not isinstance(ticker, str) or not ticker.strip() or len(ticker) > 100:
            raise ValueError("Invalid market ticker")
        if side not in ("yes", "no"):
            raise ValueError("Side must be yes or no")
        if type(quantity) is not int or not 1 <= quantity <= 50:
            raise ValueError("Quantity must be an integer from 1 to 50")
        if type(fee_cents) is not int or fee_cents < 0:
            raise ValueError("Fee must be a non-negative integer")
        if type(slippage_cents) is not int or slippage_cents < 0:
            raise ValueError("Slippage must be a non-negative integer")
        now = int(time.time()) if created_at is None else int(created_at)
        expiry = now + 60 if expires_at is None else int(expires_at)
        if expiry <= now:
            raise ValueError("Expiry must be after order creation")
        order_id = str(uuid.uuid4())
        with self._db() as db:
            if db.execute("SELECT 1 FROM paper_orders WHERE ticker=? AND status NOT IN ('FILLED','REJECTED','EXPIRED')",
                          (ticker.strip(),)).fetchone():
                raise ValueError("An active paper order already exists for this market")
            db.execute("""INSERT INTO paper_orders
                (order_id,ticker,side,requested_qty,status,created_at,expires_at,fee_cents,slippage_cents)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                (order_id,ticker.strip(),side,quantity,"SIGNAL",now,expiry,fee_cents,slippage_cents))
            self._event(db,order_id,None,"SIGNAL",now,{"requested_qty":quantity})
            db.execute("UPDATE paper_orders SET status='PENDING' WHERE order_id=?",(order_id,))
            self._event(db,order_id,"SIGNAL","PENDING",now,{"reason":"paper order staged; no exchange order sent"})
        return {"order_id":order_id,"status":"PENDING","execution_allowed":False,"real_orders_sent":False}

    def process_quote(self, order_id: str, quote: Optional[ExecutableQuote],
                      evaluated_at: Optional[int] = None) -> dict:
        now = int(time.time()) if evaluated_at is None else int(evaluated_at)
        with self._db() as db:
            order = db.execute("SELECT * FROM paper_orders WHERE order_id=?",(order_id,)).fetchone()
            if not order:
                raise KeyError("Unknown paper order")
            if order["status"] in TERMINAL:
                return {"order_id":order_id,"status":order["status"],"filled_qty":order["filled_qty"]}
            def reject(reason):
                db.execute("UPDATE paper_orders SET status='REJECTED',rejection_reason=? WHERE order_id=?",
                           (reason,order_id))
                self._event(db,order_id,order["status"],"REJECTED",now,{"reason":reason})
                return {"order_id":order_id,"status":"REJECTED","reason":reason,"filled_qty":order["filled_qty"]}
            if now >= order["expires_at"]:
                db.execute("UPDATE paper_orders SET status='EXPIRED' WHERE order_id=?",(order_id,))
                self._event(db,order_id,order["status"],"EXPIRED",now,{"reason":"order expired"})
                return {"order_id":order_id,"status":"EXPIRED","filled_qty":order["filled_qty"]}
            if quote is None:
                return reject("missing executable quote snapshot")
            if quote.ticker != order["ticker"]:
                return reject("quote ticker does not match paper order")
            replay = db.execute("""SELECT fill_id,quantity,price_cents,all_in_cost_cents
                FROM paper_fills WHERE order_id=? AND quote_captured_at=?""",
                (order_id,quote.captured_at)).fetchone()
            if replay:
                return {"order_id":order_id,"fill_id":replay["fill_id"],
                        "status":order["status"],"filled_qty":order["filled_qty"],
                        "idempotent_replay":True}
            if type(quote.captured_at) is not int or quote.captured_at < order["created_at"]:
                return reject("quote timestamp is missing or predates the paper signal")
            if quote.captured_at >= quote.settlement_at or now >= quote.settlement_at:
                return reject("quote is not strictly pre-settlement")
            if now < quote.captured_at or now - quote.captured_at > self.max_quote_age_seconds:
                return reject("quote snapshot is stale or from the future")
            price = quote.yes_ask_cents if order["side"] == "yes" else quote.no_ask_cents
            depth = quote.yes_ask_depth if order["side"] == "yes" else quote.no_ask_depth
            if type(price) is not int or not 1 <= price <= 99:
                return reject("missing or invalid executable ask")
            if type(depth) is not int or depth < 0:
                return reject("missing or invalid ask depth")
            remaining = order["requested_qty"] - order["filled_qty"]
            qty = min(remaining, depth)
            if qty <= 0:
                return reject("no executable ask depth")
            fee = order["fee_cents"] if order["filled_qty"] == 0 else 0
            slip = order["slippage_cents"] if order["filled_qty"] == 0 else 0
            contract_cost = price * qty
            all_in = contract_cost + fee + slip
            if all_in > MAX_ORDER_COST_CENTS:
                return reject("all-in paper fill exceeds $1,000 per-order cap")
            day_start = now - (now % 86400)
            day = db.execute("""SELECT COALESCE(SUM(all_in_cost_cents),0) FROM paper_fills
                WHERE filled_at >= ?""",(day_start,)).fetchone()[0]
            if int(day) + all_in > MAX_DAILY_LOSS_CENTS:
                return reject("paper fill blocked by $100 daily worst-case loss budget")
            fill_id = str(uuid.uuid4())
            db.execute("""INSERT INTO paper_fills
                (fill_id,order_id,ticker,side,quote_captured_at,filled_at,price_cents,
                 quantity,contract_cost_cents,fee_cents,slippage_cents,all_in_cost_cents,quote_json)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (fill_id,order_id,order["ticker"],order["side"],quote.captured_at,now,price,
                 qty,contract_cost,fee,slip,all_in,json.dumps(quote.__dict__,sort_keys=True)))
            filled = order["filled_qty"] + qty
            status = "FILLED" if filled == order["requested_qty"] else "PARTIALLY_FILLED"
            db.execute("UPDATE paper_orders SET filled_qty=?,status=? WHERE order_id=?",
                       (filled,status,order_id))
            self._event(db,order_id,order["status"],status,now,
                        {"fill_id":fill_id,"quantity":qty,"price_cents":price,
                         "all_in_cost_cents":all_in,"remaining_qty":order["requested_qty"]-filled})
            return {"order_id":order_id,"fill_id":fill_id,"status":status,
                    "filled_qty":filled,"remaining_qty":order["requested_qty"]-filled,
                    "fill_quantity":qty,"price_cents":price,"all_in_cost_cents":all_in,
                    "execution_allowed":False,"real_orders_sent":False}

    def expire(self, order_id: str, now: Optional[int] = None) -> dict:
        timestamp = int(time.time()) if now is None else int(now)
        with self._db() as db:
            row=db.execute("SELECT status,expires_at,filled_qty FROM paper_orders WHERE order_id=?",
                           (order_id,)).fetchone()
            if not row:
                raise KeyError("Unknown paper order")
            if row["status"] in TERMINAL:
                return {"order_id":order_id,"status":row["status"]}
            if timestamp < row["expires_at"]:
                raise ValueError("Cannot expire an order before its expiry time")
            db.execute("UPDATE paper_orders SET status='EXPIRED' WHERE order_id=?",(order_id,))
            self._event(db,order_id,row["status"],"EXPIRED",timestamp,{"reason":"unfilled remainder expired"})
            return {"order_id":order_id,"status":"EXPIRED","filled_qty":row["filled_qty"]}

    def status(self) -> dict:
        with self._db() as db:
            counts={r["status"]:r["n"] for r in db.execute(
                "SELECT status,COUNT(*) n FROM paper_orders GROUP BY status")}
            fills=db.execute("""SELECT COUNT(*) n,COALESCE(SUM(quantity),0) qty,
                COALESCE(SUM(all_in_cost_cents),0) cost FROM paper_fills""").fetchone()
        return {"orders_by_status":{s:counts.get(s,0) for s in sorted(STATUSES)},
                "fill_records":fills["n"],"filled_contracts":fills["qty"],
                "filled_all_in_cost_cents":fills["cost"],
                "execution_allowed":False,"real_orders_sent":False}
