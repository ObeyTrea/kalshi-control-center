"""Read-only quarter-hour CF-BRTI observation collector; this module never places orders."""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from urllib.parse import urlsplit
from datetime import datetime, timedelta, timezone

from btc_prediction import PredictionDataError, run_prediction
from btc_validation import record_observation
from btc_reference_benchmark import build_reference_benchmark, record_reference_snapshot
from btc_storage import validation_database_url


def storage_status(database_url=None, connect=None, expected_prediction=None, expected_benchmark=None):
    """Read back storage identity and persisted counts without exposing credentials."""
    url = database_url if database_url is not None else validation_database_url()
    if not url or not url.startswith(("postgres://", "postgresql://")):
        return {"configured": False, "status": "DATABASE_UNAVAILABLE", "execution_allowed": False}
    if connect is None:
        import psycopg
        connect = psycopg.connect
    parsed = urlsplit(url)
    target = f"{parsed.hostname or ''}/{parsed.path.lstrip('/')}"
    fingerprint = hashlib.sha256(target.encode("utf-8")).hexdigest()[:12]
    try:
        with connect(url) as db:
            with db.cursor() as cur:
                cur.execute("""
                    SELECT current_database(), current_schema(), current_user,
                           (SELECT COUNT(*) FROM btc_signal_observations),
                           (SELECT COUNT(*) FROM btc_reference_benchmark_observations),
                           (SELECT MAX(generated_at_utc) FROM btc_signal_observations),
                           (SELECT MAX(generated_at_utc) FROM btc_reference_benchmark_observations)
                """)
                row = cur.fetchone()
                signal_verified = None
                benchmark_verified = None
                if expected_prediction:
                    cur.execute("""
                        SELECT EXISTS (
                            SELECT 1 FROM btc_signal_observations
                            WHERE market_ticker = %s AND generated_at_utc = %s
                        )
                    """, (expected_prediction.get("market_ticker"), expected_prediction.get("generated_at_utc")))
                    signal_verified = bool(cur.fetchone()[0])
                if expected_benchmark:
                    cur.execute("""
                        SELECT EXISTS (
                            SELECT 1 FROM btc_reference_benchmark_observations
                            WHERE benchmark_id = %s AND benchmark_version = %s
                              AND generated_at_utc = %s
                        )
                    """, (expected_benchmark.get("benchmark_id"), expected_benchmark.get("benchmark_version"), expected_benchmark.get("generated_at_utc")))
                    benchmark_verified = bool(cur.fetchone()[0])
        return {
            "configured": True, "status": "CONNECTED", "database": row[0],
            "schema": row[1], "database_role": row[2],
            "target_fingerprint": fingerprint,
            "risk_ledger_database": (urlsplit(os.environ.get("LIVE_RISK_DB", "").strip()).path.lstrip("/").split("/", 1)[0] if os.environ.get("LIVE_RISK_DB", "").strip().startswith(("postgres://", "postgresql://")) else None),
            "risk_ledger_separate": bool(os.environ.get("LIVE_RISK_DB", "").strip() and os.environ.get("LIVE_RISK_DB", "").strip() != url),
            "signal_rows": int(row[3] or 0), "benchmark_rows": int(row[4] or 0),
            "latest_signal_at_utc": row[5].isoformat() if row[5] else None,
            "latest_benchmark_at_utc": row[6].isoformat() if row[6] else None,
            "signal_write_verified": signal_verified,
            "benchmark_write_verified": benchmark_verified,
            "execution_allowed": False,
        }
    except Exception as exc:
        return {"configured": True, "status": "STORAGE_DIAGNOSTIC_ERROR",
                "error_type": type(exc).__name__, "target_fingerprint": fingerprint,
                "execution_allowed": False}


def collect_reference_benchmark(benchmark_fn=None, record_fn=None):
    """Collect and persist an independent public-venue benchmark snapshot."""
    build = benchmark_fn or build_reference_benchmark
    verify_runtime_storage = record_fn is None
    persist = record_fn or record_reference_snapshot
    try:
        snapshot = build()
    except Exception as exc:
        return {
            "status": "BENCHMARK_UNAVAILABLE",
            "error_type": type(exc).__name__,
            "execution_allowed": False,
            "real_orders_sent": False,
        }
    try:
        saved = bool(persist(snapshot))
    except Exception as exc:
        return {
            "status": "BENCHMARK_PERSISTENCE_ERROR",
            "error_type": type(exc).__name__,
            "quality_status": snapshot.get("quality_status"),
            "execution_allowed": False,
            "real_orders_sent": False,
        }
    storage = storage_status(expected_benchmark=snapshot) if saved and verify_runtime_storage else None
    verified = storage.get("benchmark_write_verified") if storage else saved
    if saved and verify_runtime_storage and verified is not True:
        saved = False
    return {
        "status": "BENCHMARK_RECORDED" if saved else ("BENCHMARK_WRITE_UNVERIFIED" if storage else "BENCHMARK_NOT_PERSISTED"),
        "benchmark_id": snapshot.get("benchmark_id"),
        "generated_at_utc": snapshot.get("generated_at_utc"),
        "quality_status": snapshot.get("quality_status"),
        "observation_persisted": saved,
        "storage": storage,
        "execution_allowed": False,
        "real_orders_sent": False,
    }


def collect_hourly_observation(prediction_fn=None, record_fn=None):
    predict = prediction_fn or run_prediction
    verify_runtime_storage = record_fn is None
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
    storage = storage_status(expected_prediction=prediction) if saved and verify_runtime_storage else None
    verified = storage.get("signal_write_verified") if storage else saved
    if saved and verify_runtime_storage and verified is not True:
        saved = False
    paper_result = None
    if saved:
        try:
            from paper_automation import paper_trade_qualifying_prediction
            paper_result = paper_trade_qualifying_prediction(prediction)
        except Exception as exc:
            paper_result = {"status": "PAPER_AUTOMATION_ERROR", "error_type": type(exc).__name__,
                            "real_order_sent": False}
            print("btc_paper_automation_error", type(exc).__name__, flush=True)
    return {
        "paper_trade": paper_result,
        "status": "OBSERVATION_RECORDED" if saved else ("OBSERVATION_WRITE_UNVERIFIED" if storage else "OBSERVATION_NOT_PERSISTED"),
        "market_ticker": prediction.get("market_ticker"),
        "observation_persisted": saved,
        "candidate_side": prediction.get("candidate_side"),
        "generated_at_utc": prediction.get("generated_at_utc"),
        "storage": storage,
        "execution_allowed": False,
        "real_orders_sent": False,
    }


COLLECTION_LOCK = threading.Lock()


def collect_quarter_hour_cycle(force=False, min_interval=timedelta(minutes=12)):
    """Run one genuine collector cycle, avoiding duplicate watchdog triggers.

    The authenticated watchdog may invoke this when the Free web service wakes
    after an idle gap. It writes only fresh source-backed observations; it never
    backfills missed slots or fabricates records.
    """
    if not COLLECTION_LOCK.acquire(timeout=60):
        return {"status": "COLLECTION_BUSY", "execution_allowed": False,
                "real_orders_sent": False}
    try:
        if not force:
            health = storage_status()
            if health.get("status") == "CONNECTED":
                now = datetime.now(timezone.utc)
                latest = [health.get("latest_signal_at_utc"),
                          health.get("latest_benchmark_at_utc")]
                ages = []
                for value in latest:
                    if not value:
                        ages.append(None)
                        continue
                    try:
                        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
                        ages.append((now - stamp.astimezone(timezone.utc)).total_seconds())
                    except (TypeError, ValueError):
                        ages.append(None)
                if all(age is not None and -120 <= age < min_interval.total_seconds()
                       for age in ages):
                    return {"status": "SKIPPED_RECENT_COLLECTION",
                            "latest_signal_at_utc": health.get("latest_signal_at_utc"),
                            "latest_benchmark_at_utc": health.get("latest_benchmark_at_utc"),
                            "execution_allowed": False, "real_orders_sent": False}
        benchmark = collect_reference_benchmark()
        observation = collect_hourly_observation()
        try:
            from paper_automation import settle_official_paper_trades
            settlement = settle_official_paper_trades()
        except Exception as exc:
            settlement = {"status": "PAPER_SETTLEMENT_ERROR",
                          "error_type": type(exc).__name__, "real_order_sent": False}
        health = storage_status()
        result = {
            "status": "COLLECTION_CYCLE_COMPLETED" if observation.get("observation_persisted") else "COLLECTION_CYCLE_INCOMPLETE",
            "benchmark": benchmark,
            "observation": observation,
            "settlement": settlement,
            "storage": health,
            "execution_allowed": False,
            "real_orders_sent": False,
        }
        print("btc_watchdog_collection_cycle", json.dumps(result, default=str), flush=True)
        return result
    finally:
        COLLECTION_LOCK.release()


QUARTER_HOUR_COLLECTION_MINUTES = (10, 25, 40, 55)


def seconds_since_latest_collection(now=None):
    """Seconds since the most recent five-minutes-before-close collection slot."""
    now = datetime.now(timezone.utc) if now is None else now.astimezone(timezone.utc)
    minute_now = now.replace(second=0, microsecond=0)
    for minutes_back in range(16):
        candidate = minute_now - timedelta(minutes=minutes_back)
        if candidate.minute in QUARTER_HOUR_COLLECTION_MINUTES:
            return max(0.0, (now - candidate).total_seconds())
    return None


def seconds_until_next_collection(now=None):
    """Seconds until five minutes before the next UTC quarter-hour close."""
    now = datetime.now(timezone.utc) if now is None else now.astimezone(timezone.utc)
    for minute in QUARTER_HOUR_COLLECTION_MINUTES:
        if minute > now.minute:
            target = now.replace(minute=minute, second=0, microsecond=0)
            return max(0.0, (target - now).total_seconds())
    target = (now.replace(minute=10, second=0, microsecond=0) + timedelta(hours=1))
    return max(0.0, (target - now).total_seconds())


def start_quarter_hour_observation_collector():
    """Collect real CF-BRTI predictions and benchmark snapshots every 15 minutes."""
    database_url = validation_database_url()
    if not database_url:
        print("btc_quarter_hour_collector_disabled DATABASE_URL_NOT_CONFIGURED", flush=True)
        return

    def worker():
        try:
            from chatgpt_collaboration import ensure_review_store
            review_store = ensure_review_store(database_url)
            print("btc_chatgpt_review_store", json.dumps(review_store), flush=True)
        except Exception as exc:
            # ChatGPT annotations are supplemental; never stop primary collection.
            print("btc_chatgpt_review_store_error", type(exc).__name__, flush=True)
        first_cycle = True
        while True:
            since_slot = seconds_since_latest_collection()
            if first_cycle and since_slot is not None and since_slot <= 120:
                delay = 0.0
                print(json.dumps({"event": "btc_quarter_hour_collector_startup_catchup",
                                  "seconds_since_slot": round(since_slot, 1),
                                  "schedule_minutes_utc": QUARTER_HOUR_COLLECTION_MINUTES}), flush=True)
            else:
                delay = seconds_until_next_collection()
                print(json.dumps({"event": "btc_quarter_hour_collector_waiting",
                                  "next_run_in_seconds": round(delay, 1),
                                  "schedule_minutes_utc": QUARTER_HOUR_COLLECTION_MINUTES}), flush=True)
                time.sleep(max(1.0, delay))
            first_cycle = False
            cycle = collect_quarter_hour_cycle(force=False)
            print("btc_quarter_hour_cycle", json.dumps(cycle, default=str), flush=True)

    print("btc_quarter_hour_observation_collector_starting", flush=True)
    threading.Thread(target=worker, name="btc-quarter-hour-readonly-observer",
                     daemon=True).start()
