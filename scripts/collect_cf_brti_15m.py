"""Collect one point-in-time CF-BRTI prediction for each BTC 15-minute market.

Read-only: calls the existing protected prediction endpoint, verifies that the
observation was persisted, and checks that validation remains fail-closed.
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
            "User-Agent": "Kalshi-Control-Center-CF-BRTI-15m-Collector/1.0",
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
            f"{base_url}/api/btc/prediction-test", username, password
        )
        if prediction.get("observation_persisted") is not True:
            raise RuntimeError(
                "CF-BRTI prediction was generated but Postgres did not confirm persistence."
            )
        if prediction.get("settlement_data_source") != "CF_BRTI":
            raise RuntimeError("Prediction is not labeled with the required CF_BRTI source.")
        if prediction.get("execution_allowed") is not False:
            raise RuntimeError("Safety check failed: execution_allowed must be false.")
        if prediction.get("real_orders_sent") is not False:
            raise RuntimeError("Safety check failed: real_orders_sent must be false.")

        status = get_json(f"{base_url}/api/btc/validation/status", username, password)
        if status.get("execution_allowed") is not False:
            raise RuntimeError("Validation endpoint did not fail closed.")

        # Independently exercise the bot's own Production private account
        # connection. The endpoint performs GET-only balance/positions/orders/fills reads.
        account = get_json(f"{base_url}/api/account/status", username, password)
        if account.get("authenticated") is not True:
            raise RuntimeError("Production private account authentication is not working.")
        if not all(isinstance(account.get(key), list) for key in ("positions", "orders", "fills")):
            raise RuntimeError("Production private account response is missing positions, orders, or fills.")
        read_summary = account.get("read_summary")
        if not isinstance(read_summary, dict) or read_summary.get("read_only") is not True:
            raise RuntimeError("Production account read summary is missing its read-only confirmation.")

        print(json.dumps({
            "collection": "success",
            "market_ticker": prediction.get("market_ticker"),
            "generated_at_utc": prediction.get("generated_at_utc"),
            "candidate_side": prediction.get("candidate_side"),
            "observation_persisted": True,
            "validation_status": status.get("status"),
            "observations": status.get("observations"),
            "labeled_markets": status.get("labeled_markets"),
            "holdout_markets": status.get("holdout_markets"),
            "qualifying_holdout_trades": status.get("qualifying_holdout_trades"),
            "production_account_authenticated": True,
            "production_positions_read": read_summary.get("positions_count"),
            "production_recent_orders_read": read_summary.get("orders_count"),
            "production_recent_fills_read": read_summary.get("fills_count"),
            "production_orders_history_truncated": read_summary.get("orders_truncated"),
            "production_fills_history_truncated": read_summary.get("fills_truncated"),
            "execution_allowed": False,
            "real_orders_sent": False,
        }, sort_keys=True))
        return 0
    except (urllib.error.URLError, TimeoutError, ValueError, RuntimeError) as exc:
        print(f"CF-BRTI 15-minute collection failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
