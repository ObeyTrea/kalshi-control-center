"""Neon-backed, append-only research paper-order lifecycle.

This module is strictly simulated. It never submits or cancels exchange orders.
A paper fill requires a causal, fresh, ticker-matched Kalshi executable ask
and displayed depth snapshot. Filled quantities are mirrored atomically into
the existing paper_trade_ledger in the same Neon transaction.
"""
from __future__ import annotations

import json
import os
import time
import uuid
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

import psycopg

STATUSES = ("PENDING", "PARTIALLY_FILLED", "FILLED", "REJECTED", "EXPIRED", "SETTLED")
ACTIVE = ("SIGNAL", "PENDING", "PARTIALLY_FILLED")
TERMINAL = ("FILLED", "REJECTED", "EXPIRED", "SETTLED")
MAX_ORDER_COST_CENTS = 100_000
MAX_DAILY_LOSS_CENTS = 10_000
_SCHEMA_READY = set()
_SCHEMA_LOCK = threading.Lock()


def _database_url():
    return (os.environ.get("BTC_VALIDATION_DB", "") or
            os.environ.get("LIVE_RISK_DB", "")).strip()


@dataclass(frozen=True)
class ExecutableQuote:
    ticker: str
    captured_at: int
    yes_ask_cents: Optional[int]
    no_ask_cents: Optional[int]
    yes_ask_depth: int
    no_ask_depth: int
    settlement_at: int
    source: str = "KALSHI_PUBLIC_ORDERBOOK"


class PaperFillLifecycle:
    """Durable Neon lifecycle, isolated from operational orders/fills tables."""

    def __init__(self, database_url=None, source_store=None,
                 max_quote_age_seconds=15, connect=None):
        self.database_url = (database_url if database_url is not None
                             else _database_url())
        if not self.database_url.startswith(("postgres://", "postgresql://")):
            raise RuntimeError("Neon research database is required for verified paper fills")
        self.source_store = source_store or os.environ.get(
            "PAPER_SOURCE_ID", "kalshi-demo-monitor")
        self.max_quote_age_seconds = int(max_quote_age_seconds)
        self._connect = connect or psycopg.connect
        cache_key = (self.database_url, id(self._connect))
        with _SCHEMA_LOCK:
            if cache_key not in _SCHEMA_READY:
                self.ensure_schema()
                _SCHEMA_READY.add(cache_key)

    def _db(self):
        return self._connect(self.database_url)

    def ensure_schema(self):
        with self._db() as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtext('btc-paper-schema-v1'))")
            db.execute("""
                CREATE TABLE IF NOT EXISTS public.btc_paper_orders (
                    order_id UUID PRIMARY KEY,
                    source_store TEXT NOT NULL,
                    ticker TEXT NOT NULL UNIQUE,
                    side TEXT NOT NULL CHECK (side IN ('yes','no')),
                    requested_qty INTEGER NOT NULL CHECK (requested_qty > 0),
                    filled_qty INTEGER NOT NULL DEFAULT 0 CHECK (filled_qty >= 0),
                    status TEXT NOT NULL CHECK (status IN
                      ('SIGNAL','PENDING','PARTIALLY_FILLED','FILLED','REJECTED','EXPIRED','SETTLED')),
                    created_at TIMESTAMPTZ NOT NULL,
                    expires_at TIMESTAMPTZ NOT NULL,
                    fee_per_contract_cents INTEGER NOT NULL DEFAULT 0,
                    slippage_per_contract_cents INTEGER NOT NULL DEFAULT 0,
                    rejection_reason TEXT,
                    local_trade_id BIGINT,
                    settled_outcome TEXT,
                    settled_at TIMESTAMPTZ
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS public.btc_paper_fills (
                    fill_id UUID PRIMARY KEY,
                    order_id UUID NOT NULL REFERENCES public.btc_paper_orders(order_id),
                    ticker TEXT NOT NULL, side TEXT NOT NULL,
                    quote_captured_at TIMESTAMPTZ NOT NULL,
                    filled_at TIMESTAMPTZ NOT NULL,
                    price_cents INTEGER NOT NULL CHECK(price_cents BETWEEN 1 AND 99),
                    quantity INTEGER NOT NULL CHECK(quantity > 0),
                    contract_cost_cents INTEGER NOT NULL,
                    fee_cents INTEGER NOT NULL,
                    slippage_cents INTEGER NOT NULL,
                    all_in_cost_cents INTEGER NOT NULL,
                    quote_source TEXT NOT NULL,
                    quote_json JSONB NOT NULL,
                    UNIQUE(order_id, quote_captured_at)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS public.btc_paper_order_events (
                    event_id BIGSERIAL PRIMARY KEY,
                    order_id UUID NOT NULL,
                    prior_status TEXT,
                    new_status TEXT NOT NULL,
                    event_at TIMESTAMPTZ NOT NULL,
                    details_json JSONB NOT NULL
                )
            """)
            db.execute("""
                CREATE OR REPLACE FUNCTION public.btc_paper_append_only()
                RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN RAISE EXCEPTION 'paper lifecycle records are append-only'; END;
                $$
            """)
            for table, trigger in (
                ("btc_paper_fills", "btc_paper_fills_immutable"),
                ("btc_paper_order_events", "btc_paper_events_immutable"),
            ):
                db.execute(f"DROP TRIGGER IF EXISTS {trigger} ON public.{table}")
                db.execute(f"""CREATE TRIGGER {trigger}
                    BEFORE UPDATE OR DELETE ON public.{table}
                    FOR EACH ROW EXECUTE FUNCTION public.btc_paper_append_only()""")
            db.execute("""CREATE INDEX IF NOT EXISTS btc_paper_orders_status_idx
                ON public.btc_paper_orders(status, created_at)""")
            db.execute("""CREATE INDEX IF NOT EXISTS btc_paper_fills_ticker_time_idx
                ON public.btc_paper_fills(ticker, filled_at)""")

    @staticmethod
    def _event(db, order_id, prior, new, now, details):
        db.execute("""INSERT INTO public.btc_paper_order_events
            (order_id,prior_status,new_status,event_at,details_json)
            VALUES (%s,%s,%s,%s,%s::jsonb)""",
            (order_id, prior, new, now,
             json.dumps(details, sort_keys=True, allow_nan=False)))

    def create_order(self, ticker, side, quantity, created_at=None,
                     expires_at=None, fee_cents=0, slippage_cents=0):
        if not isinstance(ticker, str) or not ticker.strip() or len(ticker) > 100:
            raise ValueError("Invalid market ticker")
        if side not in ("yes", "no"):
            raise ValueError("Side must be yes or no")
        if type(quantity) is not int or not 1 <= quantity <= 50:
            raise ValueError("Quantity must be an integer from 1 to 50")
        if type(fee_cents) is not int or fee_cents < 0:
            raise ValueError("Fee must be non-negative")
        if type(slippage_cents) is not int or slippage_cents < 0:
            raise ValueError("Slippage must be non-negative")
        now = datetime.fromtimestamp(int(time.time() if created_at is None else created_at), timezone.utc)
        expiry = datetime.fromtimestamp(int(expires_at if expires_at is not None else now.timestamp()+60), timezone.utc)
        if expiry <= now:
            raise ValueError("Expiry must be after order creation")
        order_id = uuid.uuid4()
        with self._db() as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtext('btc-paper-lifecycle'))")
            prior = db.execute("""SELECT order_id FROM public.btc_paper_orders
                WHERE ticker=%s""",(ticker.strip(),)).fetchone()
            if prior:
                raise ValueError("A paper order already exists for this market; one entry per market is enforced")
            db.execute("""INSERT INTO public.btc_paper_orders
                (order_id,source_store,ticker,side,requested_qty,status,created_at,
                 expires_at,fee_per_contract_cents,slippage_per_contract_cents)
                VALUES (%s,%s,%s,%s,%s,'SIGNAL',%s,%s,%s,%s)""",
                (order_id,self.source_store,ticker.strip(),side,quantity,now,expiry,fee_cents,slippage_cents))
            self._event(db,order_id,None,"SIGNAL",now,{"requested_qty":quantity})
            db.execute("UPDATE public.btc_paper_orders SET status='PENDING' WHERE order_id=%s",(order_id,))
            self._event(db,order_id,"SIGNAL","PENDING",now,
                        {"reason":"paper order staged; no exchange order sent"})
        return {"order_id":str(order_id),"status":"PENDING",
                "execution_allowed":False,"real_orders_sent":False}

    def process_quote(self, order_id, quote, evaluated_at=None):
        now = datetime.fromtimestamp(int(time.time() if evaluated_at is None else evaluated_at), timezone.utc)
        with self._db() as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtext('btc-paper-lifecycle'))")
            order = db.execute("""SELECT * FROM public.btc_paper_orders
                WHERE order_id=%s FOR UPDATE""",(order_id,)).fetchone()
            if not order:
                raise KeyError("Unknown paper order")
            oid, source_store, ticker, side, requested, filled, status, created, expires, fee_each, slip_each, rejection, local_id = order[:13]
            if status in TERMINAL:
                return {"order_id":str(oid),"status":status,"filled_qty":filled}
            def reject(reason):
                db.execute("""UPDATE public.btc_paper_orders
                    SET status='REJECTED',rejection_reason=%s WHERE order_id=%s""",(reason,oid))
                self._event(db,oid,status,"REJECTED",now,{"reason":reason})
                return {"order_id":str(oid),"status":"REJECTED","reason":reason,
                        "filled_qty":filled,"execution_allowed":False,"real_orders_sent":False}
            if now >= expires:
                db.execute("UPDATE public.btc_paper_orders SET status='EXPIRED' WHERE order_id=%s",(oid,))
                self._event(db,oid,status,"EXPIRED",now,{"reason":"order expired"})
                return {"order_id":str(oid),"status":"EXPIRED","filled_qty":filled}
            if quote is None:
                return reject("missing executable quote snapshot")
            if quote.ticker != ticker:
                return reject("quote ticker does not match paper order")
            if quote.source != "KALSHI_PUBLIC_ORDERBOOK":
                return reject("unsupported executable quote source")
            captured = datetime.fromtimestamp(quote.captured_at, timezone.utc) if type(quote.captured_at) is int and quote.captured_at > 0 else None
            if captured is None or captured > created:
                return reject("quote timestamp is missing or follows the paper signal")
            if type(quote.settlement_at) is not int or quote.settlement_at <= 0:
                return reject("official market settlement timestamp is missing or invalid")
            settlement = datetime.fromtimestamp(quote.settlement_at, timezone.utc)
            if captured >= settlement or now >= settlement:
                return reject("quote is not strictly pre-settlement")
            if now < captured or (now-captured).total_seconds() > self.max_quote_age_seconds:
                return reject("quote snapshot is stale or from the future")
            replay = db.execute("""SELECT fill_id,quantity FROM public.btc_paper_fills
                WHERE order_id=%s AND quote_captured_at=%s""",(oid,captured)).fetchone()
            if replay:
                return {"order_id":str(oid),"fill_id":str(replay[0]),"status":status,
                        "filled_qty":filled,"idempotent_replay":True}
            price = quote.yes_ask_cents if side == "yes" else quote.no_ask_cents
            depth = quote.yes_ask_depth if side == "yes" else quote.no_ask_depth
            if type(price) is not int or not 1 <= price <= 99:
                return reject("missing or invalid executable ask")
            if type(depth) is not int or depth < 0:
                return reject("missing or invalid ask depth")
            qty = min(requested-filled, depth)
            if qty <= 0:
                return reject("no executable ask depth")
            fee, slip = fee_each*qty, slip_each*qty
            contract_cost = price*qty
            all_in = contract_cost+fee+slip
            prior_cost = 0
            if local_id is not None:
                prior_row = db.execute("""SELECT cost_cents FROM public.paper_trade_ledger
                    WHERE source_store=%s AND local_trade_id=%s FOR UPDATE""",
                    (self.source_store,local_id)).fetchone()
                prior_cost = int(prior_row[0]) if prior_row else 0
            if prior_cost + all_in > MAX_ORDER_COST_CENTS:
                return reject("cumulative all-in paper order exceeds $1,000 per-order cap")
            day_start = now.replace(hour=0,minute=0,second=0,microsecond=0)
            daily = db.execute("""SELECT
                COALESCE((SELECT SUM(pnl_cents) FROM public.paper_trade_ledger
                    WHERE source_store=%s AND settled=TRUE AND COALESCE(settled_at,created_at)>=%s),0),
                COALESCE((SELECT SUM(cost_cents) FROM public.paper_trade_ledger
                    WHERE source_store=%s AND settled=FALSE),0)""",
                (self.source_store,day_start,self.source_store)).fetchone()
            worst_case = int(daily[0])-int(daily[1])-all_in
            if worst_case < -MAX_DAILY_LOSS_CENTS:
                return reject("paper fill blocked by $100 daily worst-case loss budget")
            fill_id = uuid.uuid4()
            quote_data = {
                "ticker":quote.ticker,"captured_at":quote.captured_at,
                "yes_ask_cents":quote.yes_ask_cents,"no_ask_cents":quote.no_ask_cents,
                "yes_ask_depth":quote.yes_ask_depth,"no_ask_depth":quote.no_ask_depth,
                "settlement_at":quote.settlement_at,"source":quote.source,
                "timestamp_basis":"local_collection_timestamp",
            }
            db.execute("""INSERT INTO public.btc_paper_fills
                (fill_id,order_id,ticker,side,quote_captured_at,filled_at,price_cents,
                 quantity,contract_cost_cents,fee_cents,slippage_cents,all_in_cost_cents,
                 quote_source,quote_json)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)""",
                (fill_id,oid,ticker,side,captured,now,price,qty,contract_cost,fee,slip,
                 all_in,quote.source,json.dumps(quote_data,sort_keys=True)))
            if local_id is None:
                local_id = db.execute("""SELECT COALESCE(MAX(local_trade_id),0)+1
                    FROM public.paper_trade_ledger WHERE source_store=%s""",
                    (self.source_store,)).fetchone()[0]
                db.execute("""INSERT INTO public.paper_trade_ledger
                    (source_store,local_trade_id,ticker,side,price_cents,quantity,cost_cents,
                     created_at,settled,pnl_cents,fee_cents,slippage_cents,contract_cost_cents)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,FALSE,0,%s,%s,%s)""",
                    (self.source_store,local_id,ticker,side,price,qty,all_in,now,fee,slip,contract_cost))
            else:
                prior = db.execute("""SELECT quantity,cost_cents,price_cents,fee_cents,
                    slippage_cents,contract_cost_cents FROM public.paper_trade_ledger
                    WHERE source_store=%s AND local_trade_id=%s FOR UPDATE""",
                    (self.source_store,local_id)).fetchone()
                old_qty,old_cost,old_price,old_fee,old_slip,old_contract = prior
                total_qty=old_qty+qty
                weighted=(old_price*old_qty+price*qty)//total_qty
                db.execute("""UPDATE public.paper_trade_ledger SET quantity=%s,cost_cents=%s,
                    price_cents=%s,fee_cents=%s,slippage_cents=%s,contract_cost_cents=%s,
                    mirrored_at=NOW() WHERE source_store=%s AND local_trade_id=%s""",
                    (total_qty,old_cost+all_in,weighted,old_fee+fee,old_slip+slip,
                     old_contract+contract_cost,self.source_store,local_id))
            new_filled=filled+qty
            new_status="FILLED" if new_filled==requested else "PARTIALLY_FILLED"
            db.execute("""UPDATE public.btc_paper_orders SET filled_qty=%s,status=%s,
                local_trade_id=%s WHERE order_id=%s""",(new_filled,new_status,local_id,oid))
            self._event(db,oid,status,new_status,now,{"fill_id":str(fill_id),
                "quantity":qty,"price_cents":price,"all_in_cost_cents":all_in,
                "remaining_qty":requested-new_filled,"local_trade_id":local_id})
            return {"order_id":str(oid),"fill_id":str(fill_id),"status":new_status,
                "filled_qty":new_filled,"remaining_qty":requested-new_filled,
                "fill_quantity":qty,"price_cents":price,"all_in_cost_cents":all_in,
                "execution_allowed":False,"real_orders_sent":False}

    def expire(self, order_id, now=None):
        timestamp=datetime.fromtimestamp(int(time.time() if now is None else now),timezone.utc)
        with self._db() as db:
            row=db.execute("""SELECT status,expires_at,filled_qty FROM public.btc_paper_orders
                WHERE order_id=%s FOR UPDATE""",(order_id,)).fetchone()
            if not row: raise KeyError("Unknown paper order")
            if row[0] in TERMINAL: return {"order_id":str(order_id),"status":row[0]}
            if timestamp < row[1]: raise ValueError("Cannot expire an order before its expiry time")
            db.execute("UPDATE public.btc_paper_orders SET status='EXPIRED' WHERE order_id=%s",(order_id,))
            self._event(db,order_id,row[0],"EXPIRED",timestamp,{"reason":"unfilled remainder expired"})
            return {"order_id":str(order_id),"status":"EXPIRED","filled_qty":row[2]}

    def expire_due_orders(self, now=None):
        timestamp = datetime.fromtimestamp(
            int(time.time() if now is None else now), timezone.utc)
        with self._db() as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtext('btc-paper-lifecycle'))")
            rows = db.execute("""SELECT order_id,status FROM public.btc_paper_orders
                WHERE source_store=%s AND status IN ('SIGNAL','PENDING','PARTIALLY_FILLED')
                  AND expires_at<=%s FOR UPDATE""",
                (self.source_store,timestamp)).fetchall()
            for order_id,status in rows:
                db.execute("""UPDATE public.btc_paper_orders SET status='EXPIRED'
                    WHERE order_id=%s""",(order_id,))
                self._event(db,order_id,status,"EXPIRED",timestamp,
                            {"reason":"order expiry reached; unfilled remainder closed"})
        return len(rows)

    def mark_settled(self, ticker, outcome, settled_at=None):
        """Atomically settle only previously filled quantities using official outcome."""
        if outcome not in ("yes", "no"):
            raise ValueError("Invalid official outcome")
        timestamp = datetime.fromtimestamp(
            int(time.time() if settled_at is None else settled_at), timezone.utc)
        results = []
        with self._db() as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtext('btc-paper-lifecycle'))")
            rows = db.execute("""SELECT order_id,status,local_trade_id,side,filled_qty,
                    settled_outcome,settled_at
                FROM public.btc_paper_orders
                WHERE source_store=%s AND ticker=%s AND filled_qty>0
                  AND status IN ('FILLED','PARTIALLY_FILLED','EXPIRED','REJECTED','SETTLED')
                FOR UPDATE""", (self.source_store, ticker)).fetchall()
            for order_id, status, local_id, side, filled_qty, prior_outcome, prior_settled_at in rows:
                if status == "SETTLED" and prior_outcome not in (None, outcome):
                    raise RuntimeError("Official settlement conflicts with the already-recorded paper order outcome")
                ledger = db.execute("""SELECT quantity,cost_cents,settled,pnl_cents,settled_at
                    FROM public.paper_trade_ledger
                    WHERE source_store=%s AND local_trade_id=%s FOR UPDATE""",
                    (self.source_store, local_id)).fetchone()
                if not ledger:
                    raise RuntimeError("Filled paper order is missing its durable paper_trade_ledger row")
                quantity, cost, already_settled, prior_pnl, ledger_settled_at = ledger
                pnl = (100 * quantity - cost) if side == outcome else -cost
                if already_settled:
                    if int(prior_pnl) != pnl:
                        raise RuntimeError("Official settlement conflicts with the already-recorded paper ledger P&L")
                    effective_settled_at = ledger_settled_at or prior_settled_at or timestamp
                    if status != "SETTLED" or prior_outcome != outcome or prior_settled_at != effective_settled_at:
                        db.execute("""UPDATE public.btc_paper_orders SET status='SETTLED',
                            settled_outcome=%s,settled_at=%s WHERE order_id=%s""",
                            (outcome, effective_settled_at, order_id))
                        self._event(db, order_id, status, "SETTLED", effective_settled_at,
                                    {"official_outcome": outcome, "filled_quantity": quantity,
                                     "paper_pnl_cents": pnl, "local_trade_id": local_id,
                                     "reconciled_existing_ledger_settlement": True})
                    results.append({"ticker": ticker, "quantity": quantity,
                                    "pnl_cents": pnl, "settled": True,
                                    "reconciled": status != "SETTLED"})
                    continue
                db.execute("""UPDATE public.paper_trade_ledger
                    SET settled=TRUE,pnl_cents=%s,settled_at=%s,mirrored_at=NOW()
                    WHERE source_store=%s AND local_trade_id=%s""",
                    (pnl, timestamp, self.source_store, local_id))
                db.execute("""UPDATE public.btc_paper_orders SET status='SETTLED',
                    settled_outcome=%s,settled_at=%s WHERE order_id=%s""",
                    (outcome, timestamp, order_id))
                if status != "SETTLED":
                    self._event(db, order_id, status, "SETTLED", timestamp,
                                {"official_outcome": outcome, "filled_quantity": quantity,
                                 "paper_pnl_cents": pnl, "local_trade_id": local_id})
                results.append({"ticker": ticker, "quantity": quantity,
                                "pnl_cents": pnl, "settled": True,
                                "reconciled": status == "SETTLED"})
        return results

    def status(self):
        self.expire_due_orders()
        with self._db() as db:
            rows=db.execute("""SELECT status,COUNT(*) FROM public.btc_paper_orders
                WHERE source_store=%s GROUP BY status""",(self.source_store,)).fetchall()
            fills=db.execute("""SELECT COUNT(*),COALESCE(SUM(quantity),0),
                COALESCE(SUM(all_in_cost_cents),0) FROM public.btc_paper_fills f
                JOIN public.btc_paper_orders o USING(order_id)
                WHERE o.source_store=%s""",(self.source_store,)).fetchone()
            settled=db.execute("""SELECT COUNT(*) FROM public.btc_paper_orders
                WHERE source_store=%s AND status='SETTLED'""",(self.source_store,)).fetchone()[0]
            signal_orders=db.execute("""SELECT COUNT(*) FROM public.btc_paper_order_events e
                JOIN public.btc_paper_orders o USING(order_id)
                WHERE o.source_store=%s AND e.new_status='SIGNAL'""",
                (self.source_store,)).fetchone()[0]
            signals=db.execute("""SELECT COUNT(*) FROM public.btc_signal_observations
                WHERE candidate_side IS NOT NULL""").fetchone()[0]
            submitted=db.execute("""SELECT COUNT(*) FROM public.btc_paper_orders
                WHERE source_store=%s""",(self.source_store,)).fetchone()[0]
        counts={row[0]:row[1] for row in rows}
        fully_filled = counts.get("FILLED",0) + counts.get("SETTLED",0)
        return {"orders_by_status":{s:counts.get(s,0) for s in STATUSES},
                "signal_observations":signals,"signal_orders":signal_orders,
                "submitted_paper_orders":submitted,
                "fully_filled_trades":fully_filled,
                "fill_records":fills[0],"filled_contracts":fills[1],
                "filled_all_in_cost_cents":fills[2],"settled_orders":settled,
                "execution_allowed":False,"real_orders_sent":False}
