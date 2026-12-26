"""Call the protected Render signal endpoint and verify durable observation storage.

This collector is intentionally read-only: it never creates or cancels orders.
The Render app performs the Postgres write using its own LIVE_RISK_DB setting.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import urllib.error
import urllib.request


def get_json(url: str, username: str, password: str) -> dict:
    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "Authorization": f"Basic {token}",
            "User-Agent": "Kalshi-Control-Center-Hourly-Collector/1.0",
        },
        method="GET",
    )
    with urllib.request.urlopen(request, timeout=45) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise RuntimeError("Bot returned an unexpected response.")
    return payload


def main() -> int:
    base_url = os.environ.get(
        "BOT_BASE_URL", "https://kalshi-demo-monitor.onrender.com"
    ).rstrip("/")
    username = os.environ.get("BOT_APP_USERNAME", "").strip()
    password = os.environ.get("BOT_APP_PASSWORD", "")
    if not username or not password:
        print(
            "Missing GitHub Actions secrets BOT_APP_USERNAME or BOT_APP_PASSWORD.",
            file=sys.stderr,
        )
        return 2

    try:
        prediction = get_json(
            f"{base_url}/api/btc/independent-prediction", username, password
        )
        if prediction.get("observation_persisted") is not True:
            raise RuntimeError(
                "Signal was generated but Postgres did not confirm persistence."
            )
        if prediction.get("execution_allowed") is not False:
            raise RuntimeError("Safety check failed: execution_allowed must be false.")
        if prediction.get("real_orders_sent") is not False:
            raise RuntimeError("Safety check failed: real_orders_sent must be false.")

        status = get_json(f"{base_url}/api/btc/validation/status", username, password)
        if status.get("execution_allowed") is not False:
            raise RuntimeError("Validation endpoint did not fail closed.")

        print(
            json.dumps(
                {
                    "collection": "success",
                    "market_ticker": prediction.get("market_ticker"),
                    "candidate_side": prediction.get("candidate_side"),
                    "observation_persisted": True,
                    "validation_status": status.get("status"),
                    "observations": status.get("observations"),
                    "labeled_markets": status.get("labeled_markets"),
                    "holdout_markets": status.get("holdout_markets"),
                    "execution_allowed": False,
                    "real_orders_sent": False,
                },
                sort_keys=True,
            )
        )
        return 0
    except (urllib.error.URLError, TimeoutError, ValueError, RuntimeError) as exc:
        print(f"Hourly BTC collection failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
