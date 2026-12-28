"""Read-only Production account snapshots with bounded, cursor-safe pagination."""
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


def _timestamp(row: dict):
    if not isinstance(row, dict):
        return None
    return (row.get("created_time") or row.get("ts") or
            row.get("settled_time") or row.get("last_updated_ts"))


def _read_collection(private_get, endpoint: str, collection_key: str,
                     base_params: dict | None = None, page_size: int = 100,
                     max_pages: int = 100) -> dict:
    """Read sequential pages; fail closed on repeated cursors or invalid bounds."""
    if type(page_size) is not int or not 1 <= page_size <= 1000:
        raise ValueError("page_size must be an integer from 1 through 1000")
    if type(max_pages) is not int or not 1 <= max_pages <= 1000:
        raise ValueError("max_pages must be an integer from 1 through 1000")
    params = dict(base_params or {})
    params["limit"] = page_size
    cursor = None
    seen = set()
    rows = []
    pages = 0
    while pages < max_pages:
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
    times = sorted(str(value) for value in (_timestamp(row) for row in rows) if value)
    return {
        "items": rows,
        "count": len(rows),
        "pages_read": pages,
        "next_cursor": cursor,
        "truncated": bool(cursor),
        "oldest_timestamp": times[0] if times else None,
        "newest_timestamp": times[-1] if times else None,
    }


def read_private_account(private_get, page_size: int = 100,
                         max_pages: int = 100) -> dict:
    """Read balance, positions, orders, fills, and settlements; never writes."""
    balance = private_get("/portfolio/balance")
    collections = {
        "positions": _read_collection(
            private_get, "/portfolio/positions", "market_positions",
            {"count_filter": "position"}, page_size, max_pages,
        ),
        "orders": _read_collection(
            private_get, "/portfolio/orders", "orders", {}, page_size, max_pages,
        ),
        "fills": _read_collection(
            private_get, "/portfolio/fills", "fills", {}, page_size, max_pages,
        ),
        "settlements": _read_collection(
            private_get, "/portfolio/settlements", "settlements", {}, page_size, max_pages,
        ),
    }
    result = {"balance": balance}
    for name, collection in collections.items():
        result[name] = collection["items"]
    summary = {}
    for name, collection in collections.items():
        summary[f"{name}_count"] = collection["count"]
        summary[f"{name}_pages_read"] = collection["pages_read"]
        summary[f"{name}_truncated"] = collection["truncated"]
        summary[f"{name}_next_cursor"] = collection["next_cursor"]
        summary[f"{name}_oldest_timestamp"] = collection["oldest_timestamp"]
        summary[f"{name}_newest_timestamp"] = collection["newest_timestamp"]
    summary.update({
        "read_only": True,
        "orders_submitted": False,
        "orders_cancelled": False,
        "max_pages_per_collection": max_pages,
        "page_size": page_size,
    })
    result["read_summary"] = summary
    return result
