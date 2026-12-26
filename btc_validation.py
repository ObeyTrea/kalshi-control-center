"""Persistent, fail-closed observation log for the independent BTC signal.

This records point-in-time inputs for later research. It does not place orders,
infer settlements, or treat Coinbase spot as the Kalshi settlement benchmark.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone


def _database_url(environ=None):
    env = os.environ if environ is None else environ
    url = env.get("LIVE_RISK_DB", "").strip()
    if not url.startswith(("postgres://", "postgresql://")):
        return None
    return url


def record_observation(prediction, database_url=None, connect=None):
    """Persist a single signal snapshot to managed Postgres; return False if unavailable."""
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
    # Store the complete immutable point-in-time snapshot. Outcome columns are
    # intentionally not populated by the collector.
    payload = json.dumps(prediction, separators=(",", ":"), allow_nan=False)
    with connect(url) as db:
        with db.cursor() as cur:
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


def validation_status(database_url=None, connect=None):
    """Report actual labeled sample counts; never promotes unvalidated data."""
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
                SELECT COUNT(*),
                       COUNT(DISTINCT market_ticker) FILTER (
                         WHERE settlement_outcome IN ('yes','no')
                           AND settlement_source = 'KALSHI_OFFICIAL'
                       )
                FROM btc_signal_observations
            """)
            total, labeled = cur.fetchone()
            cur.execute("""
                SELECT COUNT(DISTINCT market_ticker)
                FROM (
                    SELECT market_ticker,
                           ROW_NUMBER() OVER (ORDER BY MAX(generated_at_utc)) AS rn,
                           COUNT(*) OVER () AS n
                    FROM btc_signal_observations
                    WHERE settlement_outcome IN ('yes','no')
                      AND settlement_source = 'KALSHI_OFFICIAL'
                    GROUP BY market_ticker
                ) labeled
                WHERE rn > n * 0.70
            """)
            holdout = cur.fetchone()[0]
            # Count only markets in the chronological holdout that also have
            # an explicit candidate side and a valid executable ask for that side.
            # This is a sample-eligibility count, not a profitability claim.
            cur.execute("""
                WITH market_labels AS (
                    SELECT market_ticker,
                           MAX(generated_at_utc) AS last_observed_at,
                           BOOL_OR(
                               candidate_side = 'yes'
                               AND yes_ask > 0 AND yes_ask < 1
                               OR candidate_side = 'no'
                               AND no_ask > 0 AND no_ask < 1
                           ) AS has_qualifying_trade
                    FROM btc_signal_observations
                    WHERE settlement_outcome IN ('yes','no')
                      AND settlement_source = 'KALSHI_OFFICIAL'
                    GROUP BY market_ticker
                ),
                ranked AS (
                    SELECT market_ticker, has_qualifying_trade,
                           ROW_NUMBER() OVER (
                               ORDER BY last_observed_at, market_ticker
                           ) AS rn,
                           COUNT(*) OVER () AS market_count
                    FROM market_labels
                )
                SELECT COUNT(*) FILTER (
                    WHERE rn > market_count * 0.70 AND has_qualifying_trade
                )
                FROM ranked
            """)
            trades = cur.fetchone()[0]
    # This collector alone does not claim P&L validation. A separately reviewed
    # backtest must account for executable fills, fees and slippage.
    passed = False
    return {
        "status": "NOT_VALIDATED",
        "observations": int(total or 0),
        "labeled_markets": int(labeled or 0),
        "holdout_markets": int(holdout or 0),
        "qualifying_holdout_trades": int(trades or 0),
        "fee_and_slippage_adjusted_pnl": None,
        "execution_allowed": passed,
        "reason": "Settlement labels and a fee/slippage-aware chronological backtest are required; observation collection alone cannot approve trading.",
    }
