"""Fail the free-tier watchdog when durable BTC collection is stale.

This checks the protected Render storage-status endpoint. It never creates,
changes, or backfills observations and never interacts with order endpoints.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone


def parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Collection timestamp is missing a timezone.")
    return parsed.astimezone(timezone.utc)


def evaluate_storage_status(payload: dict, now: datetime | None = None,
                            max_age: timedelta = timedelta(minutes=25)) -> dict:
    """Require a connected Neon ledger and recent genuine signal + benchmark rows."""
    now = now or datetime.now(timezone.utc)
    if payload.get("status") != "CONNECTED":
        raise RuntimeError("Neon storage status is not CONNECTED.")
    if payload.get("execution_allowed") is not False:
        raise RuntimeError("Safety check failed: execution_allowed must be false.")
    checked = {}
    for field, label in (
        ("latest_signal_at_utc", "BTC signal observation"),
        ("latest_benchmark_at_utc", "reference benchmark"),
    ):
        raw = payload.get(field)
        if not raw:
            raise RuntimeError(f"No persisted {label} timestamp is available.")
        observed = parse_utc(raw)
        age = now - observed
        if age < timedelta(minutes=-2):
            raise RuntimeError(f"{label} timestamp is unexpectedly in the future.")
        if age > max_age:
            raise RuntimeError(f"{label} is stale ({int(age.total_seconds() // 60)} minutes old).")
        checked[field] = observed.isoformat()
    return {
        "status": "FRESH",
        "signal_rows": payload.get("signal_rows"),
        "benchmark_rows": payload.get("benchmark_rows"),
        **checked,
        "execution_allowed": False,
        "real_orders_sent": False,
    }


def fetch_storage_status(base_url: str, username: str, password: str) -> dict:
    token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
    request = urllib.request.Request(
        base_url.rstrip("/") + "/api/btc/storage/status",
        headers={"Accept": "application/json", "Authorization": f"Basic {token}",
                 "User-Agent": "Kalshi-Control-Center-Free-Tier-Watchdog/1.0"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise RuntimeError("Render returned an unexpected storage-status payload.")
    return payload


def main() -> int:
    base_url = os.environ.get("BOT_BASE_URL", "https://kalshi-demo-monitor.onrender.com").rstrip("/")
    username = os.environ.get("BOT_APP_USERNAME", "").strip()
    password = os.environ.get("BOT_APP_PASSWORD", "")
    if not username or not password:
        print("Missing BOT_APP_USERNAME or BOT_APP_PASSWORD.", file=sys.stderr)
        return 2
    try:
        result = evaluate_storage_status(fetch_storage_status(base_url, username, password))
        print(json.dumps(result, sort_keys=True))
        return 0
    except (urllib.error.URLError, TimeoutError, ValueError, RuntimeError) as exc:
        print(f"BTC collection watchdog failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
