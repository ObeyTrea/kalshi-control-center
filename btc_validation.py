"""Persistent CF-BRTI signal observations and fee-aware chronological validation."""
from __future__ import annotations

import json
import math
import os
from datetime import datetime

from paper_automation import (
    FEE_RATE,
    MIN_EDGE_ELIGIBILITY_PERCENT,
    MAX_EDGE_ELIGIBILITY_PERCENT,
)
from paper_engine import MAX_DAILY_LOSS_CENTS, MAX_TRADE_COST_CENTS
from btc_prediction import signal_strength_score


MIN_SIGNAL_STRENGTH_SCORE = 1
MAX_SIGNAL_STRENGTH_SCORE = 999
DEFAULT_SLIPPAGE_CENTS = 1
VALIDATION_OBSERVATION_SELECTION_RULE = "earliest eligible pre-settlement observation per market"
MAX_ALL_IN_CENTS = MAX_TRADE_COST_CENTS
PAPER_DAILY_LOSS_LIMIT_CENTS = MAX_DAILY_LOSS_CENTS


def _parse_aware_timestamp(value):
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return parsed if parsed.tzinfo is not None else None


def _valid_pre_settlement_quote(row):
    generated = _parse_aware_timestamp(row.get("generated_at_utc"))
    settlement = _parse_aware_timestamp(row.get("settlement_time_utc"))
    quote = _parse_aware_timestamp(row.get("quote_observed_at_utc"))
    feature_asof = _parse_aware_timestamp(row.get("feature_asof_utc"))
    return bool(generated and settlement and quote and feature_asof
                and feature_asof <= quote <= generated < settlement)

def _valid_executable_snapshot(row, side):
    """Require a causal, source-backed orderbook snapshot and one contract of ask depth."""
    generated = _parse_aware_timestamp(row.get("generated_at_utc"))
    settlement = _parse_aware_timestamp(row.get("settlement_time_utc"))
    feature_asof = _parse_aware_timestamp(row.get("feature_asof_utc"))
    snapshot = _parse_aware_timestamp(row.get("quote_snapshot_observed_at_utc"))
    if not (generated and settlement and feature_asof and snapshot
            and feature_asof <= snapshot <= generated < settlement
            and row.get("quote_snapshot_source") == "KALSHI_PUBLIC_ORDERBOOK"):
        return False
    depth_key = "yes_ask_depth" if side == "yes" else "no_ask_depth"
    depth = row.get(depth_key)
    if isinstance(depth, bool):
        return False
    try:
        return int(depth) >= 1
    except (TypeError, ValueError):
        return False


def _database_url(environ=None):
    from btc_storage import validation_database_url
    return validation_database_url(environ)


def record_observation(prediction, database_url=None, connect=None):
    """Persist one immutable point-in-time CF-BRTI signal snapshot."""
    url = database_url if database_url is not None else _database_url()
    if not url:
        return False
    if connect is None:
        import psycopg
        connect = psycopg.connect
    ticker = prediction.get("market_ticker")
    generated = prediction.get("generated_at_utc")
    if not isinstance(ticker, str) or not ticker or not isinstance(generated, str):
        raise ValueError("Prediction is missing its market ticker or timestamp.")
    payload = json.dumps(prediction, separators=(",", ":"), allow_nan=False)
    with connect(url) as db:
        with db.cursor() as cur:
            # Serialize first-time DDL with the settlement backfill writer.
            cur.execute("SELECT pg_advisory_xact_lock(867530916)")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS btc_signal_observations (
                    observation_id BIGSERIAL PRIMARY KEY,
                    market_ticker TEXT NOT NULL,
                    generated_at_utc TIMESTAMPTZ NOT NULL,
                    feature_asof_utc TIMESTAMPTZ,
                    settlement_time_utc TIMESTAMPTZ,
                    candidate_side TEXT,
                    yes_ask NUMERIC,
                    no_ask NUMERIC,
                    prediction_json JSONB NOT NULL,
                    settlement_outcome TEXT,
                    settlement_source TEXT,
                    settled_at_utc TIMESTAMPTZ,
                    UNIQUE (market_ticker, generated_at_utc)
                )
            """)
            cur.execute("""
                INSERT INTO btc_signal_observations
                    (market_ticker, generated_at_utc, feature_asof_utc,
                     settlement_time_utc, candidate_side, yes_ask, no_ask,
                     prediction_json)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
                ON CONFLICT (market_ticker, generated_at_utc) DO NOTHING
            """, (
                ticker, generated,
                (prediction.get("features") or {}).get("feature_asof_utc"),
                prediction.get("close_time_utc"),
                prediction.get("candidate_side"),
                prediction.get("yes_ask"), prediction.get("no_ask"), payload,
            ))
    return True


def _fee_cents(price):
    """Kalshi taker fee on the executable whole-cent price, rounded up."""
    price_cents = math.ceil(float(price) * 100.0 - 1e-12)
    executable_price = price_cents / 100.0
    return math.ceil(FEE_RATE * executable_price * (1.0 - executable_price) * 100.0 - 1e-12)


def evaluate_observations(rows, train_fraction=0.70, slippage_cents=DEFAULT_SLIPPAGE_CENTS):
    """Evaluate the last chronological 30% using actual asks and official labels."""
    if not 0.50 <= train_fraction <= 0.85:
        raise ValueError("train_fraction must be between 0.50 and 0.85.")
    if isinstance(slippage_cents, bool) or not isinstance(slippage_cents, int) or not 0 <= slippage_cents <= 10:
        raise ValueError("slippage_cents must be an integer from 0 through 10.")

    valid = []
    for row in rows:
        if row.get("settlement_source") != "KALSHI_OFFICIAL":
            continue
        outcome = str(row.get("settlement_outcome") or "").lower()
        if outcome not in ("yes", "no"):
            continue
        if row.get("data_source") != "CF_BRTI":
            continue
        if not _valid_pre_settlement_quote(row):
            continue
        try:
            yes_ask = float(row["yes_ask"])
            no_ask = float(row["no_ask"])
            probability = float(row["model_yes_probability"])
            midpoint = float(row.get("market_midpoint_probability",
                                      (yes_ask + 1.0 - no_ask) / 2.0))
        except (KeyError, TypeError, ValueError):
            continue
        if not all(math.isfinite(v) for v in (yes_ask, no_ask, probability, midpoint)):
            continue
        if not (0.01 <= yes_ask <= 0.99 and 0.01 <= no_ask <= 0.99
                and 0.0 <= probability <= 1.0 and 0.0 <= midpoint <= 1.0):
            continue
        valid.append({
            "ticker": row.get("market_ticker"),
            "candidate_side": row.get("candidate_side"),
            "time": row.get("settlement_time_utc") or row.get("settled_at_utc"),
            "generated_at_utc": row.get("generated_at_utc"),
            "settlement_time_utc": row.get("settlement_time_utc"),
            "feature_asof_utc": row.get("feature_asof_utc"),
            "quote_snapshot_observed_at_utc": row.get("quote_snapshot_observed_at_utc"),
            "quote_snapshot_source": row.get("quote_snapshot_source"),
            "yes_ask_depth": row.get("yes_ask_depth"),
            "no_ask_depth": row.get("no_ask_depth"),
            "signal_strength_score": row.get("signal_strength_score"),
            "outcome": 1 if outcome == "yes" else 0,
            "yes_ask": yes_ask, "no_ask": no_ask,
            "probability": probability, "midpoint": midpoint,
        })

    # Select one immutable decision snapshot per market. Choosing the latest
    # row allowed later snapshots to replace earlier decisions and made
    # qualifying-trade counts drift while the holdout market count stayed fixed.
    valid.sort(key=lambda item: (
        str(item["ticker"] or ""),
        _parse_aware_timestamp(item["generated_at_utc"]),
    ))
    first_by_market = {}
    for item in valid:
        first_by_market.setdefault(item["ticker"], item)
    valid = list(first_by_market.values())
    valid.sort(key=lambda item: (str(item["time"] or ""), str(item["ticker"] or "")))
    split = int(len(valid) * train_fraction)
    holdout = valid[split:]
    pnls = []
    wins = 0
    brier_model = []
    brier_market = []
    for row in holdout:
        label = row["outcome"]
        brier_model.append((row["probability"] - label) ** 2)
        brier_market.append((row["midpoint"] - label) ** 2)
        # Paper entry uses the directional model edge in percentage points.
        # The separately recorded integer score is provenance only.
        # Brier scoring remains independent of the entry rule.
        yes_edge = row["probability"] - row["midpoint"]
        no_edge = row["midpoint"] - row["probability"]
        choices = []
        for side, ask, directional_edge in (("yes", row["yes_ask"], yes_edge),
                                             ("no", row["no_ask"], no_edge)):
            # Historical rows without a persisted score are not retroactively
            # assigned one; keep the source-recorded score as provenance.
            score = row.get("signal_strength_score")
            # A historical non-candidate is not retroactively promoted just
            # because its stored probability gap would now point in a direction.
            if row.get("candidate_side") != side:
                continue
            edge_percent = directional_edge * 100.0
            if (not math.isfinite(edge_percent)
                    or not MIN_EDGE_ELIGIBILITY_PERCENT <= edge_percent <= MAX_EDGE_ELIGIBILITY_PERCENT
                    or directional_edge <= 0):
                continue
            if (isinstance(score, bool) or not isinstance(score, int)
                    or not MIN_SIGNAL_STRENGTH_SCORE <= score <= MAX_SIGNAL_STRENGTH_SCORE
                    or score != signal_strength_score(row["probability"] - row["midpoint"])):
                continue
            if not _valid_executable_snapshot(row, side):
                continue
            price_cents = math.ceil(ask * 100.0 - 1e-12)
            fee_cents = _fee_cents(ask)
            all_in_cents = price_cents + fee_cents + slippage_cents
            if all_in_cents <= MAX_ALL_IN_CENTS:
                choices.append((side, ask, directional_edge, all_in_cents, score))
        if not choices:
            continue
        side, ask, _edge, all_in_cents, _score = max(choices, key=lambda choice: choice[2])
        won = (label == 1) if side == "yes" else (label == 0)
        pnl = (100 if won else 0) - all_in_cents
        pnls.append(pnl)
        wins += int(won)

    count = len(pnls)
    pnl_total = sum(pnls)
    model_score = sum(brier_model) / len(brier_model) if brier_model else None
    market_score = sum(brier_market) / len(brier_market) if brier_market else None
    gates = {
        "at_least_500_out_of_sample_markets": len(holdout) >= 500,
        "at_least_100_qualifying_holdout_trades": count >= 100,
        "positive_fee_and_slippage_adjusted_pnl": pnl_total > 0,
        "model_brier_beats_market_midpoint_baseline": (
            model_score is not None and market_score is not None and model_score < market_score
        ),
    }
    passed = all(gates.values())
    return {
        "status": "PASS" if passed else "NOT_VALIDATED",
        "validation_observation_selection_rule": VALIDATION_OBSERVATION_SELECTION_RULE,
        "holdout_markets": len(holdout),
        "qualifying_holdout_trades": count,
        "trade_win_rate": wins / count if count else None,
        "fee_and_slippage_adjusted_pnl_cents": pnl_total if count else None,
        "average_net_pnl_cents_per_trade": pnl_total / count if count else None,
        "model_brier_score": model_score,
        "market_midpoint_baseline_brier_score": market_score,
        "assumed_slippage_cents_per_contract": slippage_cents,
        "max_all_in_cost_cents_per_contract": MAX_ALL_IN_CENTS,
        "paper_entry_edge_eligibility_percentage_range": {
            "minimum": MIN_EDGE_ELIGIBILITY_PERCENT,
            "maximum": MAX_EDGE_ELIGIBILITY_PERCENT,
            "inclusive": True,
            "unit": "directional percentage points",
        },
        "signal_strength_score_provenance_range": {
            "minimum": MIN_SIGNAL_STRENGTH_SCORE,
            "maximum": MAX_SIGNAL_STRENGTH_SCORE,
            "is_entry_threshold": False,
        },
        "paper_daily_loss_limit_cents": PAPER_DAILY_LOSS_LIMIT_CENTS,
        "validation_gates": gates,
        "execution_allowed": False,
    }


def validation_status(database_url=None, connect=None):
    """Report genuine sample counts and net holdout performance; never enables trading."""
    url = database_url if database_url is not None else _database_url()
    if not url:
        return {
            "status": "DATA_STORE_UNAVAILABLE", "observations": 0,
            "labeled_markets": 0, "holdout_markets": 0,
            "qualifying_holdout_trades": 0, "execution_allowed": False,
        }
    if connect is None:
        import psycopg
        connect = psycopg.connect
    with connect(url) as db:
        with db.cursor() as cur:
            cur.execute("""
                SELECT DISTINCT ON (market_ticker)
                    market_ticker, generated_at_utc, feature_asof_utc, settlement_time_utc,
                    settlement_outcome, settlement_source, settled_at_utc,
                    yes_ask, no_ask, prediction_json
                FROM btc_signal_observations
                WHERE settlement_outcome IN ('yes','no')
                  AND settlement_source = 'KALSHI_OFFICIAL'
                  AND settlement_time_utc IS NOT NULL
                  AND generated_at_utc < settlement_time_utc
                  AND feature_asof_utc IS NOT NULL
                  AND feature_asof_utc <= generated_at_utc
                  AND prediction_json->>'quote_observed_at_utc' IS NOT NULL
                  AND (prediction_json->>'quote_observed_at_utc')::timestamptz >= feature_asof_utc
                  AND (prediction_json->>'quote_observed_at_utc')::timestamptz <= generated_at_utc
                  AND (prediction_json->>'quote_observed_at_utc')::timestamptz < settlement_time_utc
                  AND yes_ask IS NOT NULL
                  AND no_ask IS NOT NULL
                  AND yes_ask BETWEEN 0.01 AND 0.99
                  AND no_ask BETWEEN 0.01 AND 0.99
                  AND prediction_json->>'settlement_data_source' = 'CF_BRTI'
                  AND jsonb_typeof(prediction_json->'model_yes_probability') = 'number'
                  AND (prediction_json->>'model_yes_probability')::numeric BETWEEN 0 AND 1
                ORDER BY market_ticker, generated_at_utc ASC
            """)
            rows = cur.fetchall()
            cur.execute("SELECT COUNT(*) FROM btc_signal_observations")
            observations = int(cur.fetchone()[0] or 0)
            cur.execute("""
                SELECT COUNT(DISTINCT market_ticker)
                FROM btc_signal_observations
                WHERE settlement_outcome IN ('yes','no')
                  AND settlement_source = 'KALSHI_OFFICIAL'
            """)
            labeled_markets = int(cur.fetchone()[0] or 0)

    normalized = []
    for row in rows:
        (ticker, generated, feature_asof, settlement_time, outcome, source, settled_at,
         yes_ask, no_ask, payload) = row
        payload = payload if isinstance(payload, dict) else {}
        normalized.append({
            "market_ticker": ticker,
            "generated_at_utc": generated,
            "feature_asof_utc": feature_asof,
            "settlement_time_utc": settlement_time,
            "settled_at_utc": settled_at,
            "quote_observed_at_utc": payload.get("quote_observed_at_utc"),
            "quote_snapshot_observed_at_utc": payload.get("quote_snapshot_observed_at_utc"),
            "quote_snapshot_source": payload.get("quote_snapshot_source"),
            "candidate_side": payload.get("candidate_side"),
            "signal_strength_score": payload.get("signal_strength_score"),
            "yes_ask_depth": payload.get("yes_ask_depth"),
            "no_ask_depth": payload.get("no_ask_depth"),
            "settlement_outcome": outcome,
            "settlement_source": source,
            "yes_ask": float(yes_ask) if yes_ask is not None else None,
            "no_ask": float(no_ask) if no_ask is not None else None,
            "data_source": payload.get("settlement_data_source"),
            "model_yes_probability": payload.get("model_yes_probability"),
            "market_midpoint_probability": payload.get("market_midpoint_probability"),
        })
    result = evaluate_observations(normalized)
    result.update({
        "observations": observations,
        "labeled_markets": labeled_markets,
        "execution_allowed": False,
        "reason": "Official settlement labels are joined to recorded CF-BRTI observations; passing research gates still does not authorize live orders.",
    })
    return result
