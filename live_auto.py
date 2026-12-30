"""Production hourly BTC automation, permanently fail-closed behind readiness gates.

This module is intentionally inert unless the user explicitly enables all three
controls: LIVE_AUTO_TRADING_ENABLED=1, LIVE_TRADING_ENABLED=1, and
LIVE_EMERGENCY_STOP=OFF. The readiness provider must independently report
execution_allowed=True after the lifecycle and strategy gates pass.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import time
from datetime import datetime, timedelta, timezone

from btc_model import EDGE_THRESHOLD, fee_cents
from btc_prediction import run_prediction
from btc_validation import record_observation, validation_status
from kalshi_live import KalshiLiveOrderClient


MAX_ALL_IN_CENTS = 100000
SLIPPAGE_CENTS = 1
DAILY_CAP_CENTS = 10000


def choose_live_candidate(prediction, max_all_in_cents=MAX_ALL_IN_CENTS,
                          slippage_cents=SLIPPAGE_CENTS):
    """Choose the best YES/NO side using the same fee-aware edge as validation."""
    if not isinstance(prediction, dict):
        return None
    try:
        probability = float(prediction["model_yes_probability"])
        yes_ask = float(prediction["yes_ask"])
        no_ask = float(prediction["no_ask"])
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for value in (probability, yes_ask, no_ask)):
        return None
    if not (0.0 <= probability <= 1.0
            and 0.01 <= yes_ask <= 0.99
            and 0.01 <= no_ask <= 0.99):
        return None

    choices = []
    for side, ask, edge in (
        ("yes", yes_ask,
         probability - yes_ask - fee_cents(yes_ask) / 100.0 - slippage_cents / 100.0),
        ("no", no_ask,
         (1.0 - probability) - no_ask - fee_cents(no_ask) / 100.0
         - slippage_cents / 100.0),
    ):
        price_cents = math.ceil(ask * 100.0 - 1e-12)
        fee = fee_cents(ask)
        conservative_fee = fee_cents(price_cents / 100.0)
        all_in = price_cents + conservative_fee + slippage_cents
        if edge >= EDGE_THRESHOLD and all_in <= max_all_in_cents:
            choices.append({
                "side": side,
                "price_cents": price_cents,
                "fee_cents": conservative_fee,
                "slippage_cents": slippage_cents,
                "all_in_cost_cents": all_in,
                "net_edge": edge,
            })
    return max(choices, key=lambda item: item["net_edge"]) if choices else None


def _controls_enabled(environ=None):
    env = os.environ if environ is None else environ
    return (
        env.get("LIVE_AUTO_TRADING_ENABLED") == "1"
        and env.get("LIVE_TRADING_ENABLED") == "1"
        and env.get("LIVE_EMERGENCY_STOP", "ON").strip().upper() == "OFF"
        and env.get("KALSHI_ENV", "").strip().lower() == "production"
        and env.get("LIVE_MAX_TRADE_CENTS") == "100000"
        and env.get("LIVE_DAILY_RISK_CAP_CENTS") == "10000"
        and env.get("LIVE_RISK_ACK") == "I_ACCEPT_LIVE_RISK_LIMITS"
    )


def run_live_prediction_order(readiness_provider, client_factory=None,
                              prediction_fn=None, record_fn=None,
                              validation_fn=None, environ=None):
    """Run at most one idempotent Production order if every independent gate passes."""
    env = os.environ if environ is None else environ
    if not _controls_enabled(env):
        return {
            "status": "BLOCKED_CONTROLS",
            "reason": "Live automation, Production switch, emergency-stop, or risk acknowledgement controls are not all enabled.",
            "orders_submitted": False,
            "execution_allowed": False,
        }

    readiness = readiness_provider()
    if not readiness.get("execution_allowed"):
        return {
            "status": "BLOCKED_READINESS",
            "blockers": readiness.get("blockers", []),
            "orders_submitted": False,
            "execution_allowed": False,
        }

    validation = (readiness.get("strategy_validation") or
                  (validation_fn or validation_status)())
    required_gates = (
        "at_least_500_out_of_sample_markets",
        "at_least_100_qualifying_holdout_trades",
        "positive_fee_and_slippage_adjusted_pnl",
        "model_brier_beats_market_midpoint_baseline",
    )
    gates = validation.get("validation_gates") or {}
    if validation.get("status") != "PASS" or not all(gates.get(key) is True for key in required_gates):
        return {
            "status": "BLOCKED_VALIDATION",
            "validation": validation,
            "orders_submitted": False,
            "execution_allowed": False,
        }

    predict = prediction_fn or run_prediction
    persist = record_fn or record_observation
    prediction = predict()
    if not persist(prediction):
        return {
            "status": "BLOCKED_OBSERVATION_STORE",
            "orders_submitted": False,
            "execution_allowed": False,
        }
    if prediction.get("settlement_data_source") != "CF_BRTI":
        return {
            "status": "BLOCKED_DATA_SOURCE",
            "reason": "Only the official CF-BRTI reference may authorize a Production BTC order.",
            "orders_submitted": False,
            "execution_allowed": False,
        }
    if prediction.get("status") != "PREDICTION_AVAILABLE":
        return {
            "status": "NO_EXECUTABLE_PREDICTION",
            "reason": prediction.get("no_trade_reason"),
            "orders_submitted": False,
            "execution_allowed": False,
        }
    if float(prediction.get("seconds_left") or 0) <= 90:
        return {
            "status": "SKIPPED_MARKET_TOO_CLOSE_TO_SETTLEMENT",
            "orders_submitted": False,
            "execution_allowed": False,
        }

    ticker = prediction.get("market_ticker")
    if not isinstance(ticker, str) or not ticker.startswith("KXBTC15M-"):
        return {"status": "SKIPPED_NON_BTC15M_MARKET",
                "orders_submitted": False, "execution_allowed": False}
    candidate = choose_live_candidate(prediction)
    if candidate is None:
        return {"status": "NO_FEE_AWARE_EDGE_WITHIN_CAP",
                "orders_submitted": False, "execution_allowed": False}

    close_time = str(prediction.get("close_time_utc") or "")
    seed = f"{ticker}|{candidate['side']}|{close_time}"
    client_order_id = "BTC-SENTINEL-LIVE-" + hashlib.sha256(seed.encode()).hexdigest()[:24]
    client = (client_factory or KalshiLiveOrderClient)()
    method = client.place_yes_bid if candidate["side"] == "yes" else client.place_no_bid
    order = method(
        ticker=ticker,
        price_cents=candidate["price_cents"],
        count=1,
        client_order_id=client_order_id,
    )
    return {
        "status": "ORDER_ACCEPTED",
        "ticker": ticker,
        "side": candidate["side"],
        "price_cents": candidate["price_cents"],
        "estimated_fee_cents": candidate["fee_cents"],
        "estimated_slippage_cents": candidate["slippage_cents"],
        "estimated_all_in_cents": candidate["all_in_cost_cents"],
        "net_edge": candidate["net_edge"],
        "order": order,
        "orders_submitted": True,
        "execution_allowed": True,
    }


def seconds_until_next_quarter_hour(now=None):
    """Seconds until the next UTC 00/15/30/45-minute boundary."""
    now = datetime.now(timezone.utc) if now is None else now
    if now.tzinfo is None:
        raise ValueError("Scheduler time must be timezone-aware.")
    now = now.astimezone(timezone.utc)
    next_minute = ((now.minute // 15) + 1) * 15
    boundary = now.replace(second=0, microsecond=0)
    if next_minute == 60:
        boundary = boundary.replace(minute=0) + timedelta(hours=1)
    else:
        boundary = boundary.replace(minute=next_minute)
    return max(1.0, (boundary - now).total_seconds())


def start_live_hourly_scheduler(readiness_provider):
    """Start the fail-closed Production runner on each 15-minute UTC boundary."""
    if os.environ.get("LIVE_AUTO_TRADING_ENABLED") != "1":
        return None

    def worker():
        while True:
            time.sleep(seconds_until_next_quarter_hour())
            try:
                result = run_live_prediction_order(readiness_provider)
                print("btc_live_quarter_hour_execution", json.dumps(result, default=str), flush=True)
            except Exception as exc:
                print("btc_live_quarter_hour_execution_error", type(exc).__name__, flush=True)

    import threading
    thread = threading.Thread(target=worker, name="btc-live-quarter-hour-execution", daemon=True)
    thread.start()
    return thread
