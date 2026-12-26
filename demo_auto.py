"""Fail-closed hourly BTC 15m -> Kalshi DEMO order workflow.

This module can never submit Production orders. It requires an explicit Demo
enable flag, Demo-only credentials, and the durable PostgreSQL risk ledger.
"""
from __future__ import annotations

import hashlib
import os
from decimal import Decimal, ROUND_CEILING

from btc_prediction import run_prediction
from kalshi_demo import KalshiDemoClient
from kalshi_live import DailyRiskLedger, RiskLimitError
from demo_lifecycle import DemoLifecycleStore, reconcile_one

MAX_ORDER_CENTS = 50
DAILY_CAP_CENTS = 200
MIN_EDGE = Decimal("0.07")
SLIPPAGE_CENTS = 1
TAKER_FEE_RATE = Decimal("0.07")


def estimate_taker_fee_cents(price_cents: int, contracts: int = 1) -> int:
    """Conservative Kalshi general taker-fee estimate, rounded up to cents."""
    price = Decimal(price_cents) / Decimal("100")
    fee = TAKER_FEE_RATE * Decimal(contracts) * price * (Decimal("1") - price)
    return int((fee * Decimal("100")).to_integral_value(rounding=ROUND_CEILING))


def _client_order_id(ticker: str, close_time: str) -> str:
    digest = hashlib.sha256((ticker + "|" + close_time).encode()).hexdigest()[:48]
    return "demo-btc-" + digest


def run_demo_prediction_order(environ=None, prediction_fn=None, client=None, lifecycle_store=None):
    env = environ if environ is not None else os.environ
    if env.get("DEMO_AUTO_TRADING_ENABLED") != "1":
        return {"status": "disabled", "environment": "demo", "real_orders_sent": False}
    if env.get("LIVE_TRADING_ENABLED") == "1":
        return {"status": "blocked", "reason": "Production live switch must remain disabled while Demo automation runs.", "real_orders_sent": False}
    database_url = env.get("LIVE_RISK_DB", "").strip()
    if not database_url.startswith(("postgres://", "postgresql://")):
        return {"status": "blocked", "reason": "Durable PostgreSQL risk ledger is required; no order was sent.", "real_orders_sent": False}

    predict = prediction_fn or run_prediction
    result = predict()
    if result.get("series_ticker") != "KXBTC15M":
        return {"status": "skipped", "reason": "Prediction is not for KXBTC15M.", "prediction": result, "real_orders_sent": False}
    # Never route proxy or unvalidated model output into even the Demo order path.
    # The prediction must be based on the contract's official CF-BRTI settlement
    # reference and pass the documented chronological holdout gates.
    if result.get("settlement_data_source") != "CF_BRTI":
        return {"status": "skipped", "reason": "Official CF-BRTI settlement data is required; proxy data cannot authorize an order.", "prediction": result, "real_orders_sent": False}
    from btc_validation import validation_status
    validation = validation_status()
    if validation.get("status") != "PASS" or not all((validation.get("validation_gates") or {}).values()):
        return {"status": "skipped", "reason": "Strategy has not passed the official fee-aware out-of-sample gates.", "validation": validation, "real_orders_sent": False}
    if result.get("seconds_left", 0) <= 90:
        return {"status": "skipped", "reason": "Too close to contract close; no order sent.", "prediction": result, "real_orders_sent": False}

    fair_yes = Decimal(str(result["model_yes_probability"]))
    yes_ask = Decimal(str(result["yes_ask"]))
    no_ask = Decimal(str(result["no_ask"]))
    yes_price_for_fee = int((yes_ask * 100).to_integral_value(rounding=ROUND_CEILING))
    no_price_for_fee = int((no_ask * 100).to_integral_value(rounding=ROUND_CEILING))
    yes_fee_for_edge = estimate_taker_fee_cents(yes_price_for_fee, 1)
    no_fee_for_edge = estimate_taker_fee_cents(no_price_for_fee, 1)
    yes_edge = fair_yes - yes_ask - Decimal(yes_fee_for_edge + SLIPPAGE_CENTS) / Decimal("100")
    no_edge = (Decimal("1") - fair_yes) - no_ask - Decimal(no_fee_for_edge + SLIPPAGE_CENTS) / Decimal("100")
    choices = []
    if yes_edge >= MIN_EDGE:
        choices.append(("yes", yes_ask, yes_edge))
    if no_edge >= MIN_EDGE:
        choices.append(("no", no_ask, no_edge))
    if not choices:
        return {"status": "no_trade", "reason": "No side has at least a 7-cent net edge after fees and slippage.", "prediction": result, "real_orders_sent": False}

    outcome, ask, edge = max(choices, key=lambda row: row[2])
    price_cents = int((ask * 100).to_integral_value(rounding=ROUND_CEILING))
    fee_cents = estimate_taker_fee_cents(price_cents, 1)
    reserved_risk_cents = price_cents + fee_cents + SLIPPAGE_CENTS
    if not 1 <= price_cents < 100 or reserved_risk_cents > MAX_ORDER_CENTS:
        return {"status": "skipped", "reason": "Executable price, taker fee, and slippage exceed the $0.50 all-in per-order cap.", "prediction": result, "real_orders_sent": False}
    ticker = str(result["market_ticker"])
    client_order_id = _client_order_id(ticker, str(result["close_time_utc"]))
    api = client or KalshiDemoClient(env)
    lifecycle = lifecycle_store or DemoLifecycleStore(database_url)
    try:
        # Persist intent before risk reservation and before the network submit.
        # A crash at any later point is therefore discoverable on restart.
        lifecycle.record_intent(client_order_id, ticker, outcome)
    except Exception:
        return {"status":"blocked", "reason":"Could not persist Demo order intent; no order sent.", "real_orders_sent":False}

    ledger = DailyRiskLedger(database_url)
    try:
        ledger.reserve(client_order_id, ticker, reserved_risk_cents, DAILY_CAP_CENTS)
    except RiskLimitError as exc:
        return {"status": "risk_blocked", "reason": str(exc), "prediction": result, "real_orders_sent": False}
    except Exception:
        return {"status": "risk_blocked", "reason": "Risk reservation failed; no Demo order sent.", "prediction": result, "real_orders_sent": False}

    try:
        response = api.create_order(ticker, outcome, price_cents, 1, client_order_id=client_order_id)
        order = response.get("order", response)
        order_id = order.get("order_id")
        filled = str(order.get("fill_count_fp", order.get("fill_count", "0")))
        remaining = str(order.get("remaining_count_fp", order.get("remaining_count", "0")))
        ledger.mark_outcome(client_order_id, "accepted", order_id, filled, remaining, response)
        lifecycle_result = reconcile_one(api, lifecycle, {"client_order_id": client_order_id, "ticker": ticker, "exchange_order_id": order_id, "outcome": outcome, "state": "open"}) if order_id else {"state": "unknown"}
        return {
            "status": "submitted_demo",
            "environment": "demo",
            "real_orders_sent": False,
            "ticker": ticker,
            "outcome": outcome,
            "price_cents": price_cents,
            "reserved_risk_cents": reserved_risk_cents,
            "estimated_fee_cents": fee_cents,
            "estimated_slippage_cents": SLIPPAGE_CENTS,
            "estimated_edge": str(edge),
            "order_id": order_id,
            "filled_count": filled,
            "remaining_count": remaining,
            "lifecycle": lifecycle_result,
            "prediction": result,
        }
    except Exception as exc:
        # Do not retry an ambiguous submit. Keep the risk reservation charged.
        try:
            ledger.mark_outcome(client_order_id, "unknown", None, "0", None, {"error_type": type(exc).__name__})
            lifecycle.update(client_order_id, state="unknown", snapshot={"error_type": type(exc).__name__})
        except Exception:
            pass
        return {"status": "unknown_outcome", "reason": "Demo order outcome is unknown. Reconcile before retrying.", "real_orders_sent": False, "ticker": ticker, "client_order_id": client_order_id}



def reconcile_demo_orders(environ=None, client=None, lifecycle_store=None):
    """Recover all durable Demo intents after restart; never creates an order."""
    env = environ if environ is not None else os.environ
    database_url = env.get("LIVE_RISK_DB", "").strip()
    if not database_url.startswith(("postgres://", "postgresql://")):
        return {"status": "blocked", "reason": "Durable PostgreSQL unavailable.", "reconciled": 0}
    api = client or KalshiDemoClient(env)
    store = lifecycle_store or DemoLifecycleStore(database_url)
    results = []
    for record in store.pending():
        try:
            results.append(reconcile_one(api, store, record))
        except Exception as exc:
            # Keep the record unresolved and risk reserved; never resubmit.
            try:
                store.update(record["client_order_id"], state="unknown",
                             snapshot={"reconciliation_error": type(exc).__name__})
            except Exception:
                pass
            results.append({"client_order_id": record["client_order_id"],
                            "state": "unknown", "retry_permitted": False})
    return {"status": "complete", "reconciled": len(results), "orders": results}
