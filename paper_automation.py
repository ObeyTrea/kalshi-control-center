"""Fee-aware automatic paper lifecycle. This module never submits exchange orders."""
from __future__ import annotations

import json
import math
from datetime import datetime

from paper_engine import MAX_TRADE_COST_CENTS, PaperEngine
from neon_paper_fill_lifecycle import ExecutableQuote, PaperFillLifecycle
from btc_prediction import signal_strength_score

MIN_SIGNAL_STRENGTH_SCORE = 1
MAX_SIGNAL_STRENGTH_SCORE = 999
MIN_EDGE_ELIGIBILITY_PERCENT = 1.0
MAX_EDGE_ELIGIBILITY_PERCENT = 999.0


def edge_eligibility_percentage(edge: float, side: str):
    """Return the directional model-vs-midpoint edge in percentage points."""
    try:
        value = float(edge)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or side not in ("yes", "no"):
        return None
    directional = value if side == "yes" else -value
    return directional * 100.0


def edge_eligibility_passes(value) -> bool:
    """Apply the user's inclusive 1%-999% directional-edge eligibility band."""
    return (
        isinstance(value, (int, float)) and not isinstance(value, bool)
        and math.isfinite(float(value))
        and MIN_EDGE_ELIGIBILITY_PERCENT <= float(value) <= MAX_EDGE_ELIGIBILITY_PERCENT
    )
SLIPPAGE_CENTS_PER_CONTRACT = 1
FEE_RATE = 0.07


def _fee_cents(price_cents: int, quantity: int = 1) -> int:
    price = price_cents / 100.0
    per_contract = math.ceil(FEE_RATE * price * (1.0 - price) * 100.0 - 1e-12)
    return per_contract * quantity


def _timestamp(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def paper_trade_qualifying_prediction(prediction: dict, engine=None) -> dict:
    """Create a durable paper order and fill only against causal Kalshi depth."""
    if prediction.get("series_ticker") != "KXBTC15M" or prediction.get("settlement_data_source") != "CF_BRTI":
        return {"status": "PAPER_SKIPPED_UNTRUSTED_SOURCE", "real_order_sent": False}
    generated = _timestamp(prediction.get("generated_at_utc"))
    settlement = _timestamp(prediction.get("close_time_utc"))
    if generated is None or settlement is None or generated >= settlement:
        return {"status": "PAPER_SKIPPED_NON_PRE_SETTLEMENT_TIMESTAMP", "real_order_sent": False}
    feature_asof = _timestamp(prediction.get("feature_asof_utc"))
    if feature_asof is None:
        feature_data = prediction.get("features")
        feature_asof = _timestamp(
            feature_data.get("feature_asof_utc") if isinstance(feature_data, dict) else None
        )
    quote_observed = _timestamp(prediction.get("quote_observed_at_utc"))
    snapshot_observed = _timestamp(prediction.get("quote_snapshot_observed_at_utc"))
    if (feature_asof is None or quote_observed is None or snapshot_observed is None
            or feature_asof > quote_observed or quote_observed > generated
            or feature_asof > snapshot_observed or snapshot_observed > generated
            or quote_observed >= settlement or snapshot_observed >= settlement):
        return {"status": "PAPER_SKIPPED_INVALID_QUOTE_TIMESTAMP", "real_order_sent": False}
    if prediction.get("quote_snapshot_source") != "KALSHI_PUBLIC_ORDERBOOK":
        return {"status": "PAPER_SKIPPED_UNTRUSTED_QUOTE_SOURCE", "real_order_sent": False}
    side = prediction.get("candidate_side")
    if side not in ("yes", "no") or prediction.get("status") != "PREDICTION_AVAILABLE":
        return {"status": "PAPER_SKIPPED_NO_CANDIDATE", "real_order_sent": False}
    try:
        edge = float(prediction.get("model_minus_market"))
        ask = float(prediction.get("yes_ask" if side == "yes" else "no_ask"))
        depth = prediction.get("yes_ask_depth" if side == "yes" else "no_ask_depth")
        ticker = prediction["market_ticker"]
    except (TypeError, ValueError, KeyError):
        return {"status": "PAPER_SKIPPED_INVALID_QUOTE", "real_order_sent": False}
    if type(depth) is not int or depth < 0:
        return {"status": "PAPER_SKIPPED_MISSING_EXECUTABLE_DEPTH", "real_order_sent": False}
    if not math.isfinite(edge) or not math.isfinite(ask) or not ticker:
        return {"status": "PAPER_SKIPPED_INVALID_QUOTE", "real_order_sent": False}
    directional_edge = edge if side == "yes" else -edge
    edge_percent = edge_eligibility_percentage(edge, side)
    if not edge_eligibility_passes(edge_percent):
        return {
            "status": "PAPER_SKIPPED_EDGE_OUTSIDE_1_TO_999_PERCENT",
            "edge_eligibility_percentage": edge_percent,
            "minimum_edge_eligibility_percentage": MIN_EDGE_ELIGIBILITY_PERCENT,
            "maximum_edge_eligibility_percentage": MAX_EDGE_ELIGIBILITY_PERCENT,
            "real_order_sent": False,
        }
    score = prediction.get("signal_strength_score")
    # Retain score consistency as provenance/integrity validation only. It is
    # not the entry threshold; the independent percentage-edge gate above is.
    if (isinstance(score, bool) or not isinstance(score, int)
            or score != signal_strength_score(edge)
            or directional_edge <= 0):
        return {"status": "PAPER_SKIPPED_INVALID_SIGNAL_SCORE_OR_DIRECTION",
                "signal_strength_score": score, "real_order_sent": False}
    if not 0.01 <= ask <= 0.99:
        return {"status": "PAPER_SKIPPED_INVALID_QUOTE", "real_order_sent": False}
    price_cents = math.ceil(ask * 100.0 - 1e-12)
    quantity = 1
    if depth < quantity:
        return {"status": "PAPER_SKIPPED_INSUFFICIENT_EXECUTABLE_DEPTH",
                "available_depth": depth, "requested_quantity": quantity,
                "real_order_sent": False}
    fee_each = _fee_cents(price_cents, 1)
    slip_each = SLIPPAGE_CENTS_PER_CONTRACT
    all_in = (price_cents + fee_each + slip_each) * quantity
    if all_in > MAX_TRADE_COST_CENTS:
        return {"status": "PAPER_SKIPPED_ALL_IN_COST_CAP",
                "all_in_cost_cents": all_in,
                "max_all_in_cost_cents": MAX_TRADE_COST_CENTS,
                "real_order_sent": False}
    engine = engine or PaperEngine()
    try:
        lifecycle = PaperFillLifecycle(database_url=engine.database_url,
                                       source_store=engine.source_store)
        created_at = int(generated.timestamp())
        settlement_at = int(settlement.timestamp())
        order = lifecycle.create_order(
            ticker=ticker, side=side, quantity=quantity,
            created_at=created_at, expires_at=min(settlement_at, created_at + 60),
            fee_cents=fee_each, slippage_cents=slip_each)
        quote = ExecutableQuote(
            ticker=ticker, captured_at=int(snapshot_observed.timestamp()),
            yes_ask_cents=(math.ceil(float(prediction["yes_ask"])*100-1e-12)
                           if prediction.get("yes_ask") is not None else None),
            no_ask_cents=(math.ceil(float(prediction["no_ask"])*100-1e-12)
                          if prediction.get("no_ask") is not None else None),
            yes_ask_depth=prediction.get("yes_ask_depth", 0),
            no_ask_depth=prediction.get("no_ask_depth", 0),
            settlement_at=settlement_at,
            source=str(prediction.get("quote_snapshot_source") or "KALSHI_PUBLIC_ORDERBOOK"))
        result = lifecycle.process_quote(order["order_id"], quote)
        if result.get("filled_qty", 0):
            try:
                engine.restore_from_neon()
            except Exception:
                result["local_cache_refresh"] = "PENDING_NEON_RESTORE"
                result["paper_ledger_persisted"] = True
        result.update({
            "prediction_generated_at_utc": prediction.get("generated_at_utc"),
            "model_edge": edge,
            "directional_model_edge": directional_edge,
            "edge_eligibility_percentage": edge_percent,
            "paper_entry_min_edge_eligibility_percentage": MIN_EDGE_ELIGIBILITY_PERCENT,
            "paper_entry_max_edge_eligibility_percentage": MAX_EDGE_ELIGIBILITY_PERCENT,
            "signal_strength_score": score,
            "signal_strength_scale": "1-999 ranking score; not a percentage or calibrated confidence",
            "signal_strength_score_scale_min": MIN_SIGNAL_STRENGTH_SCORE,
            "signal_strength_score_scale_max": MAX_SIGNAL_STRENGTH_SCORE,
            "fee_rate": FEE_RATE,
            "quote_snapshot_source": quote.source,
            "quote_snapshot_observed_at_utc": snapshot_observed.isoformat(),
            "executable_depth_contracts": depth,
            "execution_allowed": False,
            "real_order_sent": False,
        })
        if result.get("status") == "FILLED":
            result["status"] = "PAPER_FILLED"
        return result
    except ValueError as exc:
        return {"status": "PAPER_SKIPPED_RISK_OR_DUPLICATE",
                "reason": str(exc)[:180], "all_in_cost_cents": all_in,
                "execution_allowed": False, "real_order_sent": False}
    except Exception as exc:
        return {"status": "PAPER_SKIPPED_LIFECYCLE_UNAVAILABLE",
                "reason": type(exc).__name__,
                "execution_allowed": False, "real_order_sent": False}


def settle_official_paper_trades(engine=None) -> dict:
    """Atomically settle filled quantities from the official Kalshi settlement archive."""
    engine = engine or PaperEngine()
    if not engine.database_url:
        return {"status": "PAPER_SETTLEMENT_NEEDS_DATABASE", "settled": 0,
                "real_order_sent": False}
    with engine._neon_connect() as db:
        rows = db.execute("""SELECT ledger.ticker, settlement.official_result,
                    settlement.settlement_ts
            FROM paper_trade_ledger AS ledger
            JOIN btc_official_market_settlements AS settlement
              ON settlement.market_ticker = ledger.ticker
            WHERE ledger.source_store = %s AND ledger.settled = FALSE
            ORDER BY settlement.settlement_ts, ledger.local_trade_id""",
            (engine.source_store,)).fetchall()
    lifecycle = PaperFillLifecycle(database_url=engine.database_url,
                                   source_store=engine.source_store)
    settled = []
    for ticker, outcome, settlement_ts in rows:
        settled.extend(lifecycle.mark_settled(
            ticker, outcome, int(settlement_ts.timestamp())))
    engine.restore_from_neon()
    return {"status": "PAPER_SETTLEMENTS_PROCESSED", "settled": len(settled),
            "settlements": settled, "real_order_sent": False}

if __name__ == "__main__":
    engine = PaperEngine()
    engine.restore_from_neon()
    print(json.dumps({
        "paper_status": engine.status(),
        "settlement": settle_official_paper_trades(engine),
    }, default=str, indent=2))
