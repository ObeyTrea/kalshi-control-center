"""Durable Demo order lifecycle and restart reconciliation.

This module is deliberately Demo-only. It never submits a new order. It only
reconciles an already-reserved client_order_id against Kalshi Demo.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation


class DemoLifecycleStore:
    def __init__(self, database_url: str, connect=None):
        if not (database_url or "").startswith(("postgres://", "postgresql://")):
            raise ValueError("Durable PostgreSQL is required for Demo lifecycle tracking.")
        self.database_url = database_url
        self._connect_override = connect
        self._initialize()

    def _connect(self):
        if self._connect_override:
            return self._connect_override(self.database_url)
        import psycopg
        return psycopg.connect(self.database_url, sslmode="require", connect_timeout=8)

    def _initialize(self):
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS kalshi_demo_order_lifecycle (
                    client_order_id TEXT PRIMARY KEY,
                    ticker TEXT NOT NULL,
                    exchange_order_id TEXT,
                    state TEXT NOT NULL CHECK (state IN
                        ('intent','unknown','open','awaiting_settlement','settled','cancelled')),
                    outcome TEXT,
                    filled_count NUMERIC(18,2) NOT NULL DEFAULT 0,
                    remaining_count NUMERIC(18,2),
                    average_fill_price TEXT,
                    exchange_status TEXT,
                    settlement_result TEXT,
                    last_snapshot JSONB,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS kalshi_demo_lifecycle_state_idx
                ON kalshi_demo_order_lifecycle (state, updated_at)
            """)

    def record_intent(self, client_order_id: str, ticker: str, outcome: str):
        with self._connect() as conn:
            conn.execute("""
                INSERT INTO kalshi_demo_order_lifecycle
                    (client_order_id,ticker,outcome,state)
                VALUES (%s,%s,%s,'intent')
                ON CONFLICT (client_order_id) DO NOTHING
            """, (client_order_id, ticker, outcome))
            row = conn.execute("""
                SELECT ticker,outcome FROM kalshi_demo_order_lifecycle
                WHERE client_order_id=%s
            """, (client_order_id,)).fetchone()
            if not row or row[0] != ticker or row[1] != outcome:
                raise ValueError("Client order ID is already associated with a different intent.")

    def pending(self, limit: int = 100):
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT client_order_id,ticker,exchange_order_id,outcome,state
                FROM kalshi_demo_order_lifecycle
                WHERE state IN ('intent','unknown','open','awaiting_settlement')
                ORDER BY created_at ASC LIMIT %s
            """, (min(max(int(limit), 1), 500),)).fetchall()
        return [dict(zip(("client_order_id","ticker","exchange_order_id","outcome","state"), r))
                for r in rows]

    def update(self, client_order_id: str, *, state: str, order_id=None,
               filled="0", remaining=None, average_fill_price=None,
               exchange_status=None, settlement_result=None, snapshot=None):
        import json
        allowed = {"intent","unknown","open","awaiting_settlement","settled","cancelled"}
        if state not in allowed:
            raise ValueError("Invalid Demo lifecycle state.")
        with self._connect() as conn:
            result = conn.execute("""
                UPDATE kalshi_demo_order_lifecycle
                SET state=%s, exchange_order_id=COALESCE(%s,exchange_order_id),
                    filled_count=%s, remaining_count=%s, average_fill_price=%s,
                    exchange_status=%s, settlement_result=%s, last_snapshot=%s::jsonb,
                    updated_at=now()
                WHERE client_order_id=%s
            """, (state, order_id, str(filled), None if remaining is None else str(remaining),
                  average_fill_price, exchange_status, settlement_result,
                  json.dumps(snapshot) if snapshot is not None else None, client_order_id))
            if result.rowcount != 1:
                raise KeyError("Demo lifecycle intent does not exist.")

    def status(self):
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT state,COUNT(*) FROM kalshi_demo_order_lifecycle GROUP BY state
            """).fetchall()
        return {state: count for state, count in rows}


def _order_payload(response):
    return response.get("order", response) if isinstance(response, dict) else {}


def _decimal_count(value, field):
    try:
        n = Decimal(str(value if value is not None else "0"))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("Invalid " + field + " from Demo order response.") from None
    if not n.is_finite() or n < 0:
        raise ValueError("Invalid " + field + " from Demo order response.")
    return n


def reconcile_one(client, store, record):
    """Reconcile one pre-recorded intent; never retries order creation."""
    cid, ticker = record["client_order_id"], record["ticker"]
    order_id = record.get("exchange_order_id")
    order = None
    if order_id:
        order = _order_payload(client.get_order(order_id))
        if order.get("ticker") and order["ticker"] != ticker:
            raise ValueError("Demo order ticker does not match the persisted intent.")
        if order.get("client_order_id") and order["client_order_id"] != cid:
            raise ValueError("Demo order client ID does not match the persisted intent.")
    else:
        # A process may have died after exchange acceptance but before persisting
        # its order ID. Search exchange history by the deterministic client ID.
        history = client.list_orders(limit=100)
        orders = history.get("orders", []) if isinstance(history, dict) else []
        match = next((o for o in orders if o.get("client_order_id") == cid and
                      (not o.get("ticker") or o.get("ticker") == ticker)), None)
        if match:
            order = match
            order_id = match.get("order_id")

    if not order:
        store.update(cid, state="unknown", snapshot={"reason":"No exchange order found; no retry permitted."})
        return {"client_order_id": cid, "state":"unknown", "retry_permitted":False}

    filled = _decimal_count(order.get("fill_count_fp", order.get("fill_count", "0")), "fill_count")
    remaining = _decimal_count(order.get("remaining_count_fp", order.get("remaining_count", "0")), "remaining_count")
    status = str(order.get("status", "unknown")).lower()

    if remaining > 0 and status in {"resting","open","active","pending"} and order_id:
        client.cancel_order(order_id, ticker)
        # Cancellation is not final until a subsequent read confirms quantities.
        order = _order_payload(client.get_order(order_id))
        filled = _decimal_count(order.get("fill_count_fp", order.get("fill_count", filled)), "fill_count")
        remaining = _decimal_count(order.get("remaining_count_fp", order.get("remaining_count", remaining)), "remaining_count")
        status = str(order.get("status", "unknown")).lower()

    snapshot = dict(order)
    terminal_statuses = {"executed", "canceled", "cancelled", "rejected", "expired"}
    if remaining > 0 and status not in terminal_statuses:
        state = "open"
    else:
        state = "awaiting_settlement"
    store.update(cid, state=state, order_id=order_id, filled=filled,
                 remaining=remaining, average_fill_price=order.get("average_fill_price"),
                 exchange_status=status, snapshot=snapshot)

    market_response = client.get_market(ticker)
    market = market_response.get("market", market_response) if isinstance(market_response, dict) else {}
    market_status = str(market.get("status", "")).lower()
    result = str(market.get("result", "")).lower()
    if market_status in {"settled","finalized"} and result in {"yes","no"}:
        store.update(cid, state="settled", order_id=order_id, filled=filled,
                     remaining=remaining, average_fill_price=order.get("average_fill_price"),
                     exchange_status=status, settlement_result=result, snapshot=snapshot)
        return {"client_order_id":cid,"state":"settled","filled_count":str(filled),
                "remaining_count":str(remaining),"settlement_result":result}
    return {"client_order_id":cid,"state":state,"filled_count":str(filled),
            "remaining_count":str(remaining),"settlement_result":None}
