"""Read-only Production account snapshot using Kalshi's authenticated GET API."""
from __future__ import annotations

from urllib.parse import urlencode


def _rows(payload: dict, key: str) -> list:
    rows = payload.get(key) if isinstance(payload, dict) else None
    if rows is None and isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        rows = payload["data"].get(key)
    return rows if isinstance(rows, list) else []


def _cursor(payload: dict):
    value = payload.get("cursor") if isinstance(payload, dict) else None
    if value is None and isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        value = payload["data"].get("cursor")
    return value


def _read_collection(private_get, endpoint: str, collection_key: str,
                     base_params: dict | None = None, page_size: int = 100,
                     max_pages: int = 3) -> dict:
    params = dict(base_params or {})
    params["limit"] = page_size
    cursor = None
    seen = set()
    rows = []
    pages = 0
    for _ in range(max_pages):
        request_params = dict(params)
        if cursor:
            if cursor in seen:
                raise RuntimeError("Kalshi repeated a cursor while reading account history")
            seen.add(cursor)
            request_params["cursor"] = cursor
        payload = private_get(endpoint + "?" + urlencode(request_params))
        rows.extend(_rows(payload, collection_key))
        pages += 1
        cursor = _cursor(payload)
        if not cursor:
            break
    return {
        "items": rows,
        "count": len(rows),
        "pages_read": pages,
        "next_cursor": cursor,
        "truncated": bool(cursor),
    }


def read_private_account(private_get, page_size: int = 100, max_pages: int = 3) -> dict:
    """Read balance, non-zero positions, recent orders and recent fills; never writes."""
    balance = private_get("/portfolio/balance")
    positions = _read_collection(
        private_get, "/portfolio/positions", "market_positions",
        {"count_filter": "position"}, page_size, max_pages,
    )
    orders = _read_collection(
        private_get, "/portfolio/orders", "orders", {}, page_size, max_pages,
    )
    fills = _read_collection(
        private_get, "/portfolio/fills", "fills", {}, page_size, max_pages,
    )
    return {
        "balance": balance,
        "positions": positions["items"],
        "orders": orders["items"],
        "fills": fills["items"],
        "read_summary": {
            "positions_count": positions["count"],
            "orders_count": orders["count"],
            "fills_count": fills["count"],
            "positions_pages_read": positions["pages_read"],
            "orders_pages_read": orders["pages_read"],
            "fills_pages_read": fills["pages_read"],
            "positions_truncated": positions["truncated"],
            "orders_truncated": orders["truncated"],
            "fills_truncated": fills["truncated"],
            "positions_next_cursor": positions["next_cursor"],
            "orders_next_cursor": orders["next_cursor"],
            "fills_next_cursor": fills["next_cursor"],
            "read_only": True,
            "orders_submitted": False,
            "orders_cancelled": False,
        },
    }
