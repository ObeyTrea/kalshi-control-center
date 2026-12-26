"""Read-only hourly CF-BRTI observation collector; this module never places orders."""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone

from btc_prediction import PredictionDataError, run_prediction
from btc_validation import record_observation


def collect_hourly_observation(prediction_fn=None, record_fn=None):
    predict = prediction_fn or run_prediction
    persist = record_fn or record_observation
    try:
        prediction = predict()
    except Exception as exc:
        return {
            "status": "PREDICTION_UNAVAILABLE",
            "error_type": type(exc).__name__,
            "reason": str(exc)[:200] if isinstance(exc, PredictionDataError) else "Prediction failed.",
            "execution_allowed": False,
            "real_orders_sent": False,
        }
    if prediction.get("series_ticker") != "KXBTC15M":
        return {"status": "SKIPPED_WRONG_SERIES", "execution_allowed": False,
                "real_orders_sent": False}
    if prediction.get("settlement_data_source") != "CF_BRTI":
        return {"status": "SKIPPED_NONOFFICIAL_SOURCE", "execution_allowed": False,
                "real_orders_sent": False}
    try:
        saved = bool(persist(prediction))
    except Exception as exc:
        # PostgreSQL exposes safe diagnostic metadata without exposing SQL values,
        # connection strings, or credentials. Preserve it so production failures
        # can be repaired from evidence rather than guessing at the constraint.
        diagnostic = {}
        sqlstate = getattr(exc, "sqlstate", None) or getattr(exc, "pgcode", None)
        diag = getattr(exc, "diag", None)
        constraint = getattr(diag, "constraint_name", None) if diag else None
        table = getattr(diag, "table_name", None) if diag else None
        if sqlstate:
            diagnostic["sqlstate"] = str(sqlstate)
        if constraint:
            diagnostic["constraint"] = str(constraint)[:120]
        if table:
            diagnostic["table"] = str(table)[:120]
        return {"status": "PERSISTENCE_ERROR", "error_type": type(exc).__name__,
                **diagnostic,
                "market_ticker": prediction.get("market_ticker"),
                "execution_allowed": False, "real_orders_sent": False}
    return {
        "status": "OBSERVATION_RECORDED" if saved else "OBSERVATION_NOT_PERSISTED",
        "market_ticker": prediction.get("market_ticker"),
        "observation_persisted": saved,
        "candidate_side": prediction.get("candidate_side"),
        "generated_at_utc": prediction.get("generated_at_utc"),
        "execution_allowed": False,
        "real_orders_sent": False,
    }


def start_hourly_observation_collector():
    """Collect immediately, then at each UTC hour boundary, without placing orders."""
    database_url = os.environ.get("LIVE_RISK_DB", "").strip()
    if not database_url.startswith(("postgres://", "postgresql://")):
        print("btc_hourly_observation_collector_disabled DATABASE_URL_NOT_CONFIGURED",
              flush=True)
        return

    def worker():
        while True:
            result = collect_hourly_observation()
            print("btc_hourly_observation", json.dumps(result, default=str), flush=True)
            now = datetime.now(timezone.utc)
            next_hour = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
            time.sleep(max(1.0, (next_hour - now).total_seconds()))

    print("btc_hourly_observation_collector_starting", flush=True)
    threading.Thread(target=worker, name="btc-hourly-readonly-observer",
                     daemon=True).start()
