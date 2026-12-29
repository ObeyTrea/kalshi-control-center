"""Recover stale BTC collection through the existing authenticated Render app.

Only genuine current observations are collected. This script never backfills,
modifies source history, or interacts with exchange order endpoints.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import timedelta

from check_btc_collection_health import (
    evaluate_storage_status,
    fetch_storage_status,
    parse_utc,
)


def post_collection_cycle(base_url: str, username: str, password: str) -> dict:
    token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
    request = urllib.request.Request(
        base_url.rstrip("/") + "/api/btc/collect",
        data=b"{}",
        method="POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Basic {token}",
            "User-Agent": "Kalshi-Control-Center-Free-Tier-Watchdog/1.0",
        },
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise RuntimeError("Render returned an unexpected collector response.")
    return payload


def main() -> int:
    base_url = os.environ.get(
        "BOT_BASE_URL", "https://kalshi-demo-monitor.onrender.com"
    ).rstrip("/")
    username = os.environ.get("BOT_APP_USERNAME", "").strip()
    password = os.environ.get("BOT_APP_PASSWORD", "")
    if not username or not password:
        print("Missing BOT_APP_USERNAME or BOT_APP_PASSWORD.", file=sys.stderr)
        return 2

    try:
        before = fetch_storage_status(base_url, username, password)
        now_age = []
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        for field in ("latest_signal_at_utc", "latest_benchmark_at_utc"):
            raw = before.get(field)
            now_age.append(
                (now - parse_utc(raw)).total_seconds() if raw else None
            )
        if (before.get("status") == "CONNECTED"
                and all(age is not None and -120 <= age < 14 * 60
                        for age in now_age)):
            print(json.dumps({
                "status": "FRESH_NO_RECOVERY_NEEDED",
                "latest_signal_at_utc": before.get("latest_signal_at_utc"),
                "latest_benchmark_at_utc": before.get("latest_benchmark_at_utc"),
                "execution_allowed": False,
                "real_orders_sent": False,
            }, sort_keys=True))
            return 0

        cycle = post_collection_cycle(base_url, username, password)
        after = fetch_storage_status(base_url, username, password)
        verified = evaluate_storage_status(after, max_age=timedelta(minutes=14))
        print(json.dumps({
            "status": "RECOVERED" if cycle.get("status") == "COLLECTION_CYCLE_COMPLETED" else cycle.get("status"),
            "collector_status": cycle.get("status"),
            "observation_status": (cycle.get("observation") or {}).get("status"),
            "benchmark_status": (cycle.get("benchmark") or {}).get("status"),
            "verified_storage": verified,
            "execution_allowed": False,
            "real_orders_sent": False,
        }, sort_keys=True))
        if cycle.get("status") not in (
            "COLLECTION_CYCLE_COMPLETED", "SKIPPED_RECENT_COLLECTION"
        ):
            return 1
        return 0
    except (urllib.error.URLError, TimeoutError, ValueError, RuntimeError) as exc:
        print(
            f"BTC collection recovery failed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
