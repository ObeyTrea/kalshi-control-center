"""Collect one authenticated CF-BRTI prediction through the existing Render app.

The Render service owns the Kalshi read credentials and writes the immutable
observation to the existing Neon research ledger. GitHub Actions never receives
or stores the Kalshi private key. This script is read-only and verifies that
the Render app confirmed durable persistence.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import urllib.error
import urllib.request


def main() -> int:
    base_url = os.environ.get(
        "BOT_BASE_URL", "https://kalshi-demo-monitor.onrender.com"
    ).rstrip("/")
    username = os.environ.get("BOT_APP_USERNAME", "").strip()
    password = os.environ.get("BOT_APP_PASSWORD", "")
    if not username or not password:
        print("Missing BOT_APP_USERNAME or BOT_APP_PASSWORD.", file=sys.stderr)
        return 2

    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    request = urllib.request.Request(
        base_url + "/api/btc/prediction-test",
        headers={
            "Accept": "application/json",
            "Authorization": f"Basic {token}",
            "User-Agent": "Kalshi-Control-Center-CF-BRTI-Hourly-Collector/1.0",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=75) as response:
            prediction = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            detail = {"error": "Render returned a non-JSON error response."}
        print(json.dumps({
            "collection": "failed",
            "http_status": exc.code,
            "detail": detail,
            "execution_allowed": False,
            "real_orders_sent": False,
        }, sort_keys=True), file=sys.stderr)
        return 1
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        print(
            f"CF-BRTI Render collection failed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 1

    safe = {
        "collection": "success" if prediction.get("observation_persisted") is True else "failed",
        "status": prediction.get("status"),
        "market_ticker": prediction.get("market_ticker"),
        "generated_at_utc": prediction.get("generated_at_utc"),
        "feature_asof_utc": prediction.get("feature_asof_utc"),
        "quote_observed_at_utc": prediction.get("quote_observed_at_utc"),
        "observation_persisted": prediction.get("observation_persisted") is True,
        "execution_allowed": prediction.get("execution_allowed", False),
        "real_orders_sent": prediction.get("real_orders_sent", False),
    }
    print(json.dumps(safe, sort_keys=True))
    if prediction.get("observation_persisted") is not True:
        print("Render did not confirm that the CF-BRTI observation was saved to Neon.", file=sys.stderr)
        return 1
    if prediction.get("execution_allowed") is not False or prediction.get("real_orders_sent") is not False:
        print("Safety assertion failed: collection must remain read-only.", file=sys.stderr)
        return 1
    if not prediction.get("market_ticker") or not prediction.get("generated_at_utc"):
        print("Persisted response is missing its market ticker or timestamp.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
