"""Read-only reconciliation of this bot's own Production orders.

Only order-detail requests using a previously persisted exchange order ID and
fill requests filtered by that exact order ID are permitted. Ticker-wide
account order/fill listings are deliberately not used. Reservations without an
exchange order ID remain unknown and charged rather than widening account access.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import quote, urlencode


TERMINAL_ORDER_STATES = {"executed", "canceled", "cancelled", "expired", "rejected"}
OPEN_ORDER_STATES = {"resting", "pending", "accepted", "partially_filled", "partially_filled_resting"}


def _decimal(value, default="0"):
    try:
        return Decimal(str(default if value is None else value))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal(default)


def _collection(payload, key):
    if not isinstance(payload, dict):
        return []
    rows = payload.get(key)
    if rows is None and isinstance(payload.get("data"), dict):
        rows = payload["data"].get(key)
    return rows if isinstance(rows, list) else []


def _cursor(payload):
    if not isinstance(payload, dict):
        return None
    value = payload.get("cursor")
    if value is None and isinstance(payload.get("data"), dict):
        value = payload["data"].get("cursor")
    return value


def _fetch_order_fills(private_get, order_id, max_pages=50):
    """Fetch fills for exactly one bot-owned exchange order; never list ticker fills."""
    if not isinstance(order_id, str) or not order_id:
        raise ValueError("A verified exchange order ID is required for fill reconciliation")
    cursor = None
    seen = set()
    rows = []
    for _ in range(max_pages):
        params = {"order_id": order_id, "limit": 100}
        if cursor:
            if cursor in seen:
                raise RuntimeError("Kalshi repeated a pagination cursor during reconciliation")
            seen.add(cursor)
            params["cursor"] = cursor
        payload = private_get("/portfolio/fills?" + urlencode(params))
        page = _collection(payload, "fills")
        if any(str(fill.get("order_id") or "") != order_id for fill in page):
            raise RuntimeError("Kalshi returned a fill outside the requested order ID")
        rows.extend(page)
        cursor = _cursor(payload)
        if not cursor:
            return rows
    if cursor:
        raise RuntimeError("Kalshi reconciliation pagination safety limit exceeded")
    return rows


def _market_payload(payload):
    if isinstance(payload, dict) and isinstance(payload.get("market"), dict):
        return payload["market"]
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        market = payload["data"].get("market")
        if isinstance(market, dict):
            return market
    return payload if isinstance(payload, dict) else {}


def reconcile_reservation(reservation, order, fills, market):
    """Pure lifecycle transition for one durable client_order_id reservation."""
    client_id = str(reservation.get("client_order_id") or "")
    ticker = str(reservation.get("ticker") or "")
    order_id = str(order.get("order_id") or "")
    order_client_id = str(order.get("client_order_id") or "")
    order_ticker = str(order.get("ticker") or order.get("market_ticker") or "")
    if not client_id or not order_id or order_ticker != ticker:
        return {
            "state": "unknown",
            "exchange_order_id": order_id or None,
            "filled_count": str(reservation.get("filled_count") or "0"),
            "remaining_count": reservation.get("remaining_count"),
            "response_json": {
                "reconciliation": {"status": "identity_mismatch",
                                   "checked_at_utc": datetime.now(timezone.utc).isoformat()}
            },
        }
    if order_client_id and order_client_id != client_id:
        return {
            "state": "unknown", "exchange_order_id": order_id,
            "filled_count": str(reservation.get("filled_count") or "0"),
            "remaining_count": reservation.get("remaining_count"),
            "response_json": {
                "reconciliation": {"status": "client_order_id_mismatch",
                                   "checked_at_utc": datetime.now(timezone.utc).isoformat()}
            },
        }

    order_fills = [
        fill for fill in fills
        if str(fill.get("order_id") or "") == order_id
    ]
    # A fill tied to this order must carry its own market identity. Do not
    # silently assume the reservation ticker when the exchange omits it.
    fill_identity_mismatch = any(
        str(fill.get("ticker") or fill.get("market_ticker") or "") != ticker
        for fill in order_fills
    )
    matched_fills = order_fills if not fill_identity_mismatch else []
    fill_count = sum((_decimal(fill.get("count_fp", fill.get("count"))) for fill in matched_fills),
                     Decimal("0"))
    reported_fill_count = _decimal(order.get("fill_count_fp", order.get("fill_count")), str(fill_count))
    remaining = order.get("remaining_count_fp", order.get("remaining_count"))
    market_data = _market_payload(market)
    result = str(market_data.get("result") or "").lower()
    settlement_ts = market_data.get("settlement_ts")
    market_final = result in ("yes", "no") and bool(settlement_ts)
    if fill_identity_mismatch:
        state = "unknown"
        reason = "fill_identity_mismatch"
    elif fill_count != reported_fill_count:
        state = "unknown"
        reason = "fill_count_mismatch"
    else:
        status = str(order.get("status") or "").lower()
        no_fills = fill_count <= 0
        if status in TERMINAL_ORDER_STATES and (no_fills or market_final):
            state = "reconciled"
            reason = "terminal_order_and_settlement_confirmed" if market_final else "terminal_unfilled_order_confirmed"
        elif status in OPEN_ORDER_STATES or status in TERMINAL_ORDER_STATES:
            state = "accepted"
            reason = "awaiting_terminal_state_or_official_settlement"
        else:
            state = "unknown"
            reason = "unrecognized_exchange_order_status"

    return {
        "state": state,
        "exchange_order_id": order_id,
        "filled_count": str(fill_count),
        "remaining_count": None if remaining is None else str(remaining),
        "response_json": {
            "reconciliation": {
                "status": reason,
                "checked_at_utc": datetime.now(timezone.utc).isoformat(),
                "exchange_order_status": str(order.get("status") or ""),
                "official_market_result": result,
                "official_settlement_ts": settlement_ts,
                "matched_fill_count": len(matched_fills),
                "reported_fill_count": str(reported_fill_count),
            },
            "order": order,
            "fills": matched_fills,
            "market": market_data,
        },
    }


def _find_order(private_get, reservation):
    client_id = str(reservation.get("client_order_id") or "")
    ticker = str(reservation.get("ticker") or "")
    exchange_order_id = reservation.get("exchange_order_id")
    if exchange_order_id:
        try:
            payload = private_get("/portfolio/orders/" + quote(str(exchange_order_id), safe=""))
        except Exception as exc:
            # Only a genuine not-found response permits history recovery. Auth,
            # rate-limit, transport, and server failures must remain visible.
            status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
            response = getattr(exc, "response", None)
            if status is None and response is not None:
                status = getattr(response, "status_code", None)
            if str(status) != "404":
                raise
        else:
            order = payload.get("order", payload) if isinstance(payload, dict) else {}
            if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
                order = payload["data"].get("order", order)
            if not isinstance(order, dict) or not order:
                raise RuntimeError("Kalshi returned an invalid order detail response during reconciliation")
            if (str(order.get("order_id") or "") != str(exchange_order_id)
                    or str(order.get("client_order_id") or "") != client_id
                    or str(order.get("ticker") or order.get("market_ticker") or "") != ticker):
                raise RuntimeError("Kalshi order detail identity mismatch during reconciliation")
            return order
    # A reservation without an exchange order ID cannot be recovered by
    # listing every order for its ticker: that would expose unrelated account
    # orders. Keep it unresolved and charged until a scoped identifier exists.
    return None


def run_production_reconciliation(private_get, ledger, market_get=None):
    """Read account orders/fills/settlements and recover every pending reservation."""
    candidates = ledger.reconciliation_candidates()
    if not candidates:
        return {
            "status": "NO_PENDING_RESERVATIONS", "reservations_checked": 0,
            "orders_submitted": False, "orders_cancelled": False,
            "execution_allowed": False,
        }
    get_market = market_get or private_get
    counts = {"accepted": 0, "reconciled": 0, "unknown": 0}
    errors = {}
    for reservation in candidates:
        client_id = reservation.get("client_order_id")
        try:
            order = _find_order(private_get, reservation)
            if order is None:
                update = {
                    "state": "unknown",
                    "exchange_order_id": reservation.get("exchange_order_id"),
                    "filled_count": str(reservation.get("filled_count") or "0"),
                    "remaining_count": reservation.get("remaining_count"),
                    "response_json": {
                        "reconciliation": {
                            "status": "order_not_found_by_client_order_id",
                            "checked_at_utc": datetime.now(timezone.utc).isoformat(),
                        }
                    },
                }
            else:
                ticker = str(reservation.get("ticker") or "")
                fills = _fetch_order_fills(private_get, str(order.get("order_id") or ""))
                market = get_market("/markets/" + quote(ticker, safe=""))
                update = reconcile_reservation(reservation, order, fills, market)
            ledger.mark_outcome(
                client_id, update["state"], update.get("exchange_order_id"),
                update["filled_count"], update.get("remaining_count"),
                update["response_json"],
            )
            counts[update["state"]] = counts.get(update["state"], 0) + 1
        except Exception as exc:
            errors[type(exc).__name__] = errors.get(type(exc).__name__, 0) + 1
    return {
        "status": "PARTIAL" if errors else "RECONCILED",
        "reservations_checked": len(candidates),
        "states": counts,
        "errors": errors,
        "orders_submitted": False,
        "orders_cancelled": False,
        "execution_allowed": False,
    }
