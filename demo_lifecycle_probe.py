"""One-time Demo-only lifecycle probe with a strict 50-cent all-in cap.

This module may submit at most one Demo IOC contract. It never accesses the
Production order client or Production API host.
"""
from __future__ import annotations

import json
import math
import os
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from kalshi_demo import KalshiDemoClient


PROBE_ID = "btc-sentinel-demo-lifecycle-v1"
CLIENT_ORDER_ID = "BTC-SENTINEL-DEMO-LIFECYCLE-V1"
MAX_ALL_IN_CENTS = 50
SLIPPAGE_CENTS = 1


def _decimal(value):
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _orderbook_levels(book, outcome):
    dollars_key = outcome + "_dollars"
    levels = book.get(dollars_key)
    if isinstance(levels, list):
        parsed = []
        for level in levels:
            if not isinstance(level, (list, tuple)) or len(level) < 2:
                continue
            price = _decimal(level[0])
            quantity = _decimal(level[1])
            if price is not None and quantity is not None:
                parsed.append((price, quantity))
        return parsed
    cents_levels = book.get(outcome)
    if isinstance(cents_levels, list):
        parsed = []
        for level in cents_levels:
            if not isinstance(level, (list, tuple)) or len(level) < 2:
                continue
            price = _decimal(level[0])
            quantity = _decimal(level[1])
            if price is not None and quantity is not None:
                parsed.append((price / Decimal("100"), quantity))
        return parsed
    return []


def choose_demo_probe_quote(orderbook_payload, max_all_in_cents=MAX_ALL_IN_CENTS,
                            slippage_cents=SLIPPAGE_CENTS):
    """Choose a marketable YES/NO ask from the opposite best bid within risk cap."""
    if not isinstance(orderbook_payload, dict):
        return None
    book = orderbook_payload.get("orderbook_fp") or orderbook_payload.get("orderbook")
    if not isinstance(book, dict) and isinstance(orderbook_payload.get("data"), dict):
        nested = orderbook_payload["data"]
        book = nested.get("orderbook_fp") or nested.get("orderbook")
    if not isinstance(book, dict):
        return None

    yes_bids = _orderbook_levels(book, "yes")
    no_bids = _orderbook_levels(book, "no")
    candidates = []
    if no_bids:
        price = (Decimal("1") - max(no_bids, key=lambda item: item[0])[0]) * 100
        quantity = max(no_bids, key=lambda item: item[0])[1]
        candidates.append(("yes", price, quantity))
    if yes_bids:
        price = (Decimal("1") - max(yes_bids, key=lambda item: item[0])[0]) * 100
        quantity = max(yes_bids, key=lambda item: item[0])[1]
        candidates.append(("no", price, quantity))

    eligible = []
    for outcome, raw_price, quantity in candidates:
        price_cents = int(math.ceil(float(raw_price) - 1e-12))
        if not 1 <= price_cents <= 99 or quantity < 1:
            continue
        price = price_cents / 100.0
        fee_cents = math.ceil(0.07 * price * (1.0 - price) * 100.0 - 1e-12)
        all_in = price_cents + fee_cents + slippage_cents
        if all_in <= max_all_in_cents:
            eligible.append({
                "outcome": outcome,
                "price_cents": price_cents,
                "available_quantity": str(quantity),
                "fee_cents": fee_cents,
                "slippage_cents": slippage_cents,
                "all_in_cost_cents": all_in,
            })
    return min(eligible, key=lambda item: item["all_in_cost_cents"]) if eligible else None


def choose_open_btc_market(markets):
    """The Demo API already filters status=open; require the BTC 15m ticker only."""
    candidates = [
        item for item in markets
        if isinstance(item, dict)
        and str(item.get("ticker") or "").startswith("KXBTC15M-")
    ]
    candidates.sort(key=lambda item: str(item.get("close_time") or ""))
    return candidates[0] if candidates else None


def _unwrap_order(payload):
    if isinstance(payload, dict) and isinstance(payload.get("order"), dict):
        return payload["order"]
    return payload if isinstance(payload, dict) else {}


def _count(order, key_fp, key):
    value = order.get(key_fp, order.get(key))
    try:
        return Decimal(str(value or "0"))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal("0")


def _ensure_probe_table(cur):
    cur.execute("""
        CREATE TABLE IF NOT EXISTS btc_demo_lifecycle_probe (
            probe_id TEXT PRIMARY KEY,
            client_order_id TEXT NOT NULL UNIQUE,
            ticker TEXT,
            outcome TEXT,
            price_cents INTEGER,
            order_id TEXT,
            state TEXT NOT NULL,
            fill_count NUMERIC NOT NULL DEFAULT 0,
            remaining_count NUMERIC,
            market_result TEXT,
            raw_order_json JSONB,
            raw_market_json JSONB,
            updated_at_utc TIMESTAMPTZ NOT NULL
        )
    """)


def _save_state(connect, database_url, ticker, outcome, price_cents, order_id,
                state, fill_count, remaining_count, market_result,
                raw_order=None, raw_market=None):
    with connect(database_url) as db:
        with db.cursor() as cur:
            _ensure_probe_table(cur)
            cur.execute("""
                UPDATE btc_demo_lifecycle_probe
                SET ticker=COALESCE(%s,ticker),
                    outcome=COALESCE(%s,outcome),
                    price_cents=COALESCE(%s,price_cents),
                    order_id=COALESCE(%s,order_id),
                    state=%s, fill_count=%s, remaining_count=%s,
                    market_result=%s, raw_order_json=%s::jsonb,
                    raw_market_json=%s::jsonb, updated_at_utc=%s
                WHERE probe_id=%s
            """, (ticker, outcome, price_cents, order_id, state,
                  str(fill_count), None if remaining_count is None else str(remaining_count),
                  market_result,
                  json.dumps(raw_order, separators=(",", ":"), default=str) if raw_order is not None else None,
                  json.dumps(raw_market, separators=(",", ":"), default=str) if raw_market is not None else None,
                  datetime.now(timezone.utc), PROBE_ID))


def run_demo_lifecycle_probe(database_url=None, connect=None, client=None):
    """Run/resume one Demo-only IOC probe; never re-submit an uncertain order."""
    if os.environ.get("BTC_SENTINEL_DEMO_LIFECYCLE_TEST_ENABLED", "0") != "1":
        return {"status": "DISABLED", "orders_submitted": False, "execution_allowed": False}
    url = database_url or os.environ.get("LIVE_RISK_DB", "").strip()
    if not url.startswith(("postgres://", "postgresql://")):
        return {"status": "DATABASE_UNAVAILABLE", "orders_submitted": False,
                "execution_allowed": False}
    if connect is None:
        import psycopg
        connect = psycopg.connect
    demo = client or KalshiDemoClient()

    with connect(url) as db:
        with db.cursor() as cur:
            _ensure_probe_table(cur)
            cur.execute("SELECT ticker, outcome, price_cents, order_id, state, fill_count, remaining_count FROM btc_demo_lifecycle_probe WHERE probe_id=%s",
                        (PROBE_ID,))
            row = cur.fetchone()
            if row is None:
                cur.execute("""
                    INSERT INTO btc_demo_lifecycle_probe
                        (probe_id, client_order_id, state, fill_count, updated_at_utc)
                    VALUES (%s,%s,'starting',0,%s)
                    ON CONFLICT (probe_id) DO NOTHING
                """, (PROBE_ID, CLIENT_ORDER_ID, datetime.now(timezone.utc)))
                row = (None, None, None, None, "starting", Decimal("0"), None)
    ticker, outcome, price_cents, order_id, state, saved_fill_count, saved_remaining = row
    if state in ("completed", "completed_unfilled_cancelled",
                 "unknown_submission", "failed"):
        return {"status": state.upper(), "order_id": order_id,
                "orders_submitted": bool(order_id), "execution_allowed": False}

    if not order_id:
        # Recover an accepted order after a restart before considering any POST.
        existing = demo.list_orders(limit=100)
        orders = existing.get("orders", []) if isinstance(existing, dict) else []
        recovered = [item for item in orders
                     if str(item.get("client_order_id") or "") == CLIENT_ORDER_ID]
        if len(recovered) > 1:
            _save_state(connect, url, ticker, outcome, price_cents, None,
                        "unknown_submission", saved_fill_count, saved_remaining, None)
            return {"status": "UNKNOWN_SUBMISSION", "orders_submitted": False,
                    "execution_allowed": False}
        if recovered:
            order = recovered[0]
            order_id = order.get("order_id")
        elif state == "submitting":
            _save_state(connect, url, ticker, outcome, price_cents, None,
                        "unknown_submission", saved_fill_count, saved_remaining, None)
            return {"status": "UNKNOWN_SUBMISSION", "orders_submitted": False,
                    "execution_allowed": False}
        else:
            markets = demo.public_markets(limit=100, series_ticker="KXBTC15M")
            chosen = choose_open_btc_market(markets)
            if chosen is None:
                _save_state(connect, url, None, None, None, None,
                            "skipped_no_market", 0, None, None)
                return {"status": "SKIPPED_NO_MARKET", "orders_submitted": False,
                        "execution_allowed": False}
            ticker = chosen["ticker"]
            quote = choose_demo_probe_quote(demo.get_orderbook(ticker))
            if quote is None:
                _save_state(connect, url, ticker, None, None, None,
                            "skipped_no_eligible_quote", 0, None, None)
                return {"status": "SKIPPED_NO_ELIGIBLE_QUOTE", "ticker": ticker,
                        "orders_submitted": False, "execution_allowed": False}
            outcome = quote["outcome"]
            price_cents = quote["price_cents"]
            # Persist 'submitting' before the only POST. If the process dies,
            # restart recovery searches by this fixed client_order_id and never
            # blindly submits a second order.
            _save_state(connect, url, ticker, outcome, price_cents, None,
                        "submitting", 0, "1", None)
            response = demo.create_order(
                ticker=ticker, outcome=outcome, price_cents=price_cents,
                count=1, client_order_id=CLIENT_ORDER_ID,
            )
            order = _unwrap_order(response)
            order_id = order.get("order_id")
            if not order_id:
                _save_state(connect, url, ticker, outcome, price_cents, None,
                            "unknown_submission", 0, "1", None, response)
                return {"status": "UNKNOWN_SUBMISSION", "ticker": ticker,
                        "orders_submitted": True, "execution_allowed": False}
            _save_state(connect, url, ticker, outcome, price_cents, order_id,
                        "submitted", _count(order, "fill_count_fp", "fill_count"),
                        _count(order, "remaining_count_fp", "remaining_count"),
                        None, order)

    response = demo.get_order(order_id)
    current_order = _unwrap_order(response)
    status = str(current_order.get("status") or "").lower()
    fill_count = _count(current_order, "fill_count_fp", "fill_count")
    remaining = _count(current_order, "remaining_count_fp", "remaining_count")
    if status in ("resting", "pending", "accepted") and remaining > 0:
        demo.cancel_order(order_id, ticker)
        response = demo.get_order(order_id)
        current_order = _unwrap_order(response)
        status = str(current_order.get("status") or "").lower()
        fill_count = _count(current_order, "fill_count_fp", "fill_count")
        remaining = _count(current_order, "remaining_count_fp", "remaining_count")

    market_payload = demo.get_market(ticker)
    market = market_payload.get("market", market_payload) if isinstance(market_payload, dict) else {}
    market_result = str(market.get("result") or "").lower()
    settlement_ts = market.get("settlement_ts")
    if fill_count > 0 and market_result in ("yes", "no") and settlement_ts:
        final_state = "completed"
    elif fill_count > 0:
        final_state = "filled_pending_settlement"
    elif status in ("canceled", "cancelled", "expired", "rejected", "executed"):
        final_state = "completed_unfilled_cancelled"
    else:
        final_state = "submitted"

    _save_state(connect, url, ticker, outcome, price_cents, order_id,
                final_state, fill_count, remaining, market_result or None,
                current_order, market)
    return {
        "status": final_state.upper(),
        "ticker": ticker,
        "outcome": outcome,
        "price_cents": price_cents,
        "all_in_cost_cap_cents": MAX_ALL_IN_CENTS,
        "order_id": order_id,
        "exchange_order_status": status,
        "fill_count": str(fill_count),
        "remaining_count": str(remaining),
        "official_market_result": market_result or None,
        "orders_submitted": True,
        "orders_cancelled": status in ("canceled", "cancelled"),
        "execution_allowed": False,
    }


def start_demo_lifecycle_probe():
    if os.environ.get("BTC_SENTINEL_DEMO_LIFECYCLE_TEST_ENABLED", "0") != "1":
        return

    def worker():
        while True:
            try:
                result = run_demo_lifecycle_probe()
                print("btc_demo_lifecycle_probe", json.dumps(result, default=str), flush=True)
                if result.get("status") in (
                    "COMPLETED", "COMPLETED_UNFILLED_CANCELLED",
                    "UNKNOWN_SUBMISSION", "FAILED",
                ):
                    return
            except Exception as exc:
                message = str(exc)[:200]
                for secret_name in ("KALSHI_DEMO_API_KEY_ID", "KALSHI_DEMO_PRIVATE_KEY"):
                    secret_value = os.environ.get(secret_name, "")
                    if secret_value:
                        message = message.replace(secret_value, "[REDACTED]")
                print("btc_demo_lifecycle_probe_error",
                      type(exc).__name__, message, flush=True)
            time.sleep(60)

    import threading
    threading.Thread(target=worker, name="btc-demo-lifecycle-probe", daemon=True).start()
