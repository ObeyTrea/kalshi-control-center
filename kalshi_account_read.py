"""Read-only Production account snapshot using Kalshi's authenticated GET API."""
from __future__ import annotations

import os
import threading
import time
from urllib.parse import urlencode

_HISTORY_SYNC_INTERVAL_SECONDS = 6 * 60 * 60
_history_sync_lock = threading.Lock()
_last_history_sync_monotonic = 0.0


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


def _maybe_sync_historical_account(private_get):
    """Backfill archived and live account records into dedicated Neon audit tables.

    The six-hour throttle prevents dashboard reads from repeatedly paging the
    complete account history. Failure is reported to the caller but never
    changes account state or the paper ledger.
    """
    global _last_history_sync_monotonic
    database_url = os.environ.get("LIVE_RISK_DB", "").strip()
    if not database_url.startswith(("postgres://", "postgresql://")):
        return {"status": "SKIPPED", "reason": "Neon PostgreSQL account-history store is not configured"}
    with _history_sync_lock:
        now = time.monotonic()
        if now - _last_history_sync_monotonic < _HISTORY_SYNC_INTERVAL_SECONDS:
            return {"status": "THROTTLED", "next_interval_seconds": _HISTORY_SYNC_INTERVAL_SECONDS}
        # Reserve the interval before network I/O so concurrent requests cannot
        # launch duplicate full-history scans. On failure, permit a retry soon.
        _last_history_sync_monotonic = now
        try:
            from kalshi_account_history_sync import run_account_history_sync
            return run_account_history_sync(private_get, database_url)
        except Exception:
            _last_history_sync_monotonic = 0.0
            raise


def read_private_account(private_get, page_size: int = 100, max_pages: int = 3) -> dict:
    """Read balance, positions, recent orders/fills and trigger a throttled history sync."""
    balance = private_get("/portfolio/balance")
    positions = _read_collection(
        private_get, "/portfolio/positions", "market_positions",
        {"settlement_status": "all"}, page_size, max_pages,
    )
    orders = _read_collection(
        private_get, "/portfolio/orders", "orders", {}, page_size, max_pages,
    )
    fills = _read_collection(
        private_get, "/portfolio/fills", "fills", {}, page_size, max_pages,
    )
    historical_sync = None
    try:
        historical_sync = _maybe_sync_historical_account(private_get)
    except Exception as exc:
        # Preserve successful read-only snapshot behavior while making the
        # persistence failure explicit to the caller and logs.
        historical_sync = {"status": "ERROR", "error_type": type(exc).__name__}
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
            "historical_sync": historical_sync,
            "read_only": True,
            "orders_submitted": False,
            "orders_cancelled": False,
            "execution_allowed": False,
        },
    }
