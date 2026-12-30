"""Independent public BTC spot collector.

Uses only public Coinbase, Kraken, Bitstamp, and Gemini spot endpoints.
It does not request Kalshi market, order-book, portfolio, or account data.
Every run is audited; venue observations and the synthetic median are persisted
to the existing research database and read back before success is reported.
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from btc_reference_benchmark import (
    BENCHMARK_ID, BENCHMARK_VERSION, ReferenceBenchmarkError,
    build_reference_benchmark,
)
from btc_storage import validation_database_url

COLLECTION_MINUTES_UTC = (10, 25, 40, 55)


def _utc(value=None):
    value = datetime.now(timezone.utc) if value is None else value
    if value.tzinfo is None:
        raise ValueError("Collection timestamps must be timezone-aware.")
    return value.astimezone(timezone.utc)


def latest_scheduled_slot(now=None):
    now = _utc(now)
    minute = now.replace(second=0, microsecond=0)
    for back in range(16):
        candidate = minute - timedelta(minutes=back)
        if candidate.minute in COLLECTION_MINUTES_UTC:
            return candidate
    return None


def seconds_until_next_slot(now=None):
    now = _utc(now)
    for minute in COLLECTION_MINUTES_UTC:
        if minute > now.minute:
            target = now.replace(minute=minute, second=0, microsecond=0)
            return max(1.0, (target - now).total_seconds())
    target = (now.replace(minute=10, second=0, microsecond=0)
              + timedelta(hours=1))
    return max(1.0, (target - now).total_seconds())


MAX_STARTUP_CATCHUP_AGE_SECONDS = 600


def startup_catchup_slot(now=None, max_age_seconds=MAX_STARTUP_CATCHUP_AGE_SECONDS):
    """Return the most recent scheduled slot if startup is within the catch-up window."""
    now = _utc(now)
    slot = latest_scheduled_slot(now)
    if slot is None:
        return None
    age = (now - slot).total_seconds()
    if 0 <= age <= max_age_seconds:
        return slot
    return None


def scheduled_slot_already_recorded(slot, database_url=None, connect=None):
    """Read-only duplicate guard: never recollect a slot already in the run audit."""
    url = database_url if database_url is not None else validation_database_url()
    if not url or not url.startswith(("postgres://", "postgresql://")):
        raise RuntimeError("Research database is not configured.")
    if connect is None:
        import psycopg
        connect = psycopg.connect
    with connect(url) as db:
        with db.cursor() as cur:
            cur.execute(
                "SELECT EXISTS (SELECT 1 FROM btc_public_collection_runs "
                "WHERE scheduled_for_utc = %s)",
                (slot,),
            )
            return bool(cur.fetchone()[0])


def _persist_and_verify(run_id, scheduled_for, started_at, snapshot=None,
                        status="SOURCE_FAILURE", error_type=None,
                        error_message=None, database_url=None, connect=None):
    url = database_url if database_url is not None else validation_database_url()
    if not url or not url.startswith(("postgres://", "postgresql://")):
        raise RuntimeError("Research database is not configured.")
    if connect is None:
        import psycopg
        connect = psycopg.connect

    completed_at = _utc()
    observations = snapshot.get("observations", []) if snapshot else []
    source_errors = snapshot.get("source_errors", {}) if snapshot else {}
    quality = snapshot.get("quality_status") if snapshot else None
    benchmark_price = snapshot.get("benchmark_price_usd") if snapshot else None
    generated_at = snapshot.get("generated_at_utc") if snapshot else None
    payload = json.dumps(snapshot, separators=(",", ":"), allow_nan=False) if snapshot else None

    with connect(url) as db:
        with db.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(867530918)")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS btc_public_collection_runs (
                    run_id UUID PRIMARY KEY,
                    scheduled_for_utc TIMESTAMPTZ NOT NULL,
                    started_at_utc TIMESTAMPTZ NOT NULL,
                    completed_at_utc TIMESTAMPTZ NOT NULL,
                    status TEXT NOT NULL,
                    benchmark_id TEXT,
                    benchmark_version TEXT,
                    benchmark_generated_at_utc TIMESTAMPTZ,
                    valid_venue_count INTEGER NOT NULL DEFAULT 0,
                    failed_venue_count INTEGER NOT NULL DEFAULT 0,
                    quality_status TEXT,
                    error_type TEXT,
                    error_message TEXT,
                    created_at_utc TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS btc_public_venue_observations (
                    observation_id BIGSERIAL PRIMARY KEY,
                    run_id UUID NOT NULL REFERENCES btc_public_collection_runs(run_id),
                    benchmark_id TEXT NOT NULL,
                    benchmark_version TEXT NOT NULL,
                    generated_at_utc TIMESTAMPTZ NOT NULL,
                    venue TEXT NOT NULL,
                    price_usd NUMERIC NOT NULL,
                    source_timestamp_utc TIMESTAMPTZ,
                    retrieved_at_utc TIMESTAMPTZ NOT NULL,
                    observation_json JSONB NOT NULL,
                    UNIQUE (run_id, venue)
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS btc_reference_benchmark_observations (
                    observation_id BIGSERIAL PRIMARY KEY,
                    benchmark_id TEXT NOT NULL,
                    benchmark_version TEXT NOT NULL,
                    generated_at_utc TIMESTAMPTZ NOT NULL,
                    benchmark_price_usd NUMERIC NOT NULL,
                    quality_status TEXT NOT NULL,
                    snapshot_json JSONB NOT NULL,
                    UNIQUE (benchmark_id, benchmark_version, generated_at_utc)
                )
            """)
            # Serialize the check and all writes under the same transaction lock.
            # The earlier startup check is only an optimization; this is the
            # authoritative guard against two instances racing on one slot.
            cur.execute(
                "SELECT EXISTS (SELECT 1 FROM btc_public_collection_runs "
                "WHERE scheduled_for_utc = %s)",
                (scheduled_for,),
            )
            if cur.fetchone()[0]:
                return {
                    "run_id": str(run_id),
                    "status": "DUPLICATE_SLOT",
                    "scheduled_for_utc": scheduled_for.isoformat(),
                    "duplicate_slot": True,
                    "database_write_verified": False,
                    "execution_allowed": False,
                    "real_orders_sent": False,
                }
            if snapshot:
                cur.execute("""
                    INSERT INTO btc_reference_benchmark_observations
                        (benchmark_id, benchmark_version, generated_at_utc,
                         benchmark_price_usd, quality_status, snapshot_json)
                    VALUES (%s,%s,%s,%s,%s,%s::jsonb)
                    ON CONFLICT (benchmark_id, benchmark_version, generated_at_utc)
                    DO NOTHING
                """, (BENCHMARK_ID, BENCHMARK_VERSION, generated_at,
                      benchmark_price, quality, payload))
            cur.execute("""
                INSERT INTO btc_public_collection_runs
                    (run_id, scheduled_for_utc, started_at_utc, completed_at_utc,
                     status, benchmark_id, benchmark_version,
                     benchmark_generated_at_utc, valid_venue_count,
                     failed_venue_count, quality_status, error_type, error_message)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (run_id) DO NOTHING
            """, (run_id, scheduled_for, started_at, completed_at, status,
                  BENCHMARK_ID if snapshot else None,
                  BENCHMARK_VERSION if snapshot else None, generated_at,
                  len(observations), len(source_errors), quality,
                  error_type, (error_message or "")[:300] or None))
            for item in observations:
                item_json = json.dumps(item, separators=(",", ":"), allow_nan=False)
                cur.execute("""
                    INSERT INTO btc_public_venue_observations
                        (run_id, benchmark_id, benchmark_version,
                         generated_at_utc, venue, price_usd,
                         source_timestamp_utc, retrieved_at_utc, observation_json)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
                    ON CONFLICT (run_id, venue) DO NOTHING
                """, (run_id, BENCHMARK_ID, BENCHMARK_VERSION, generated_at,
                      item["venue"], item["price_usd"],
                      item.get("source_timestamp_utc"), item["retrieved_at_utc"],
                      item_json))
        db.commit()
        with db.cursor() as cur:
            cur.execute("""
                SELECT status, valid_venue_count, failed_venue_count
                FROM btc_public_collection_runs WHERE run_id = %s
            """, (run_id,))
            persisted_run = cur.fetchone()
            cur.execute("""
                SELECT COUNT(*) FROM btc_public_venue_observations WHERE run_id = %s
            """, (run_id,))
            persisted_venues = int(cur.fetchone()[0] or 0)
            benchmark_verified = False
            if snapshot:
                cur.execute("""
                    SELECT EXISTS (
                        SELECT 1 FROM btc_reference_benchmark_observations
                        WHERE benchmark_id = %s AND benchmark_version = %s
                          AND generated_at_utc = %s
                    )
                """, (BENCHMARK_ID, BENCHMARK_VERSION, generated_at))
                benchmark_verified = bool(cur.fetchone()[0])

    verified = bool(
        persisted_run and persisted_run[0] == status
        and int(persisted_run[1]) == len(observations)
        and persisted_venues == len(observations)
        and (not snapshot or benchmark_verified)
    )
    if not verified:
        raise RuntimeError("Collection persistence read-back verification failed.")
    return {
        "run_id": str(run_id),
        "status": status,
        "scheduled_for_utc": scheduled_for.isoformat(),
        "completed_at_utc": completed_at.isoformat(),
        "benchmark_generated_at_utc": generated_at,
        "valid_venue_count": len(observations),
        "failed_venue_count": len(source_errors),
        "quality_status": quality,
        "venue_rows_verified": persisted_venues,
        "benchmark_write_verified": benchmark_verified,
        "database_write_verified": True,
        "execution_allowed": False,
        "real_orders_sent": False,
    }


def collect_independent_public_btc_run(now=None, benchmark_fn=None,
                                       database_url=None, connect=None):
    started = _utc(now)
    scheduled = latest_scheduled_slot(started) or started.replace(second=0, microsecond=0)
    run_id = uuid.uuid4()
    build = benchmark_fn or build_reference_benchmark
    try:
        snapshot = build(now=started.timestamp())
    except Exception as exc:
        try:
            audit = _persist_and_verify(
                run_id, scheduled, started, status="SOURCE_FAILURE",
                error_type=type(exc).__name__, error_message=str(exc),
                database_url=database_url, connect=connect,
            )
            return {**audit, "error_type": type(exc).__name__,
                    "error": str(exc)[:250]}
        except Exception as persist_exc:
            return {
                "run_id": str(run_id), "status": "SOURCE_AND_AUDIT_FAILURE",
                "source_error_type": type(exc).__name__,
                "audit_error_type": type(persist_exc).__name__,
                "execution_allowed": False, "real_orders_sent": False,
            }

    source_errors = snapshot.get("source_errors", {})
    quality = snapshot.get("quality_status")
    status = "SUCCESS" if quality == "PASS" and not source_errors else "DEGRADED"
    try:
        return _persist_and_verify(
            run_id, scheduled, started, snapshot=snapshot, status=status,
            database_url=database_url, connect=connect,
        )
    except Exception as exc:
        return {
            "run_id": str(run_id), "status": "PERSISTENCE_FAILURE",
            "error_type": type(exc).__name__,
            "valid_venue_count": len(snapshot.get("observations", [])),
            "quality_status": quality,
            "execution_allowed": False, "real_orders_sent": False,
        }



def collection_recovery_decision(now=None, last_successful_at=None,
                                 max_staleness_seconds=14 * 60,
                                 max_slot_age_seconds=MAX_STARTUP_CATCHUP_AGE_SECONDS):
    """Decide whether to collect the current slot; never replay historical slots."""
    now = _utc(now)
    if last_successful_at is not None:
        last_successful_at = _utc(last_successful_at)
        age = (now - last_successful_at).total_seconds()
        if age < -30:
            return {"status": "SKIPPED_FUTURE_TIMESTAMP",
                    "age_seconds": age, "execution_allowed": False}
        if age <= max_staleness_seconds:
            return {"status": "SKIPPED_RECENT_COLLECTION",
                    "age_seconds": age, "execution_allowed": False}

    slot = latest_scheduled_slot(now)
    slot_age = (now - slot).total_seconds() if slot is not None else None
    if slot is None or slot_age < 0 or slot_age > max_slot_age_seconds:
        return {"status": "SKIPPED_OUTSIDE_SLOT_WINDOW",
                "scheduled_for_utc": slot.isoformat() if slot else None,
                "slot_age_seconds": slot_age, "execution_allowed": False}
    return {"status": "RECOVERY_REQUIRED",
            "scheduled_for_utc": slot.isoformat(),
            "slot_age_seconds": slot_age, "execution_allowed": False}


def recover_independent_public_btc_collection(now=None, database_url=None,
                                                connect=None):
    """Collect only the current scheduled slot when persisted data is stale.

    The watchdog may recover a current slot after a service wake-up. It never
    synthesizes observations for older missed slots and never calls an exchange
    account, market, order-book, order, fill, or settlement endpoint.
    """
    now = _utc(now)
    url = database_url if database_url is not None else validation_database_url()
    if not url or not url.startswith(("postgres://", "postgresql://")):
        return {"status": "DATABASE_UNAVAILABLE", "execution_allowed": False,
                "real_orders_sent": False}
    if connect is None:
        import psycopg
        connect = psycopg.connect

    try:
        with connect(url) as db:
            with db.cursor() as cur:
                cur.execute("SELECT to_regclass('public.btc_public_collection_runs')")
                table_exists = bool(cur.fetchone()[0])
                last_successful_at = None
                if table_exists:
                    cur.execute("""
                        SELECT MAX(completed_at_utc)
                        FROM btc_public_collection_runs
                        WHERE status = 'SUCCESS' AND quality_status = 'PASS'
                    """)
                    last_successful_at = cur.fetchone()[0]
    except Exception as exc:
        return {"status": "FRESHNESS_CHECK_FAILED",
                "error_type": type(exc).__name__,
                "execution_allowed": False, "real_orders_sent": False}

    decision = collection_recovery_decision(now, last_successful_at)
    if decision["status"] != "RECOVERY_REQUIRED":
        return {**decision, "execution_allowed": False,
                "real_orders_sent": False}

    slot = latest_scheduled_slot(now)
    try:
        # A brand-new database has no run table yet; the collector's existing
        # persistence path creates it transactionally on this first real run.
        if table_exists and scheduled_slot_already_recorded(
                slot, database_url=url, connect=connect):
            return {"status": "SKIPPED_SLOT_ALREADY_RECORDED",
                    "scheduled_for_utc": slot.isoformat(),
                    "execution_allowed": False, "real_orders_sent": False}
    except Exception as exc:
        return {"status": "DUPLICATE_CHECK_FAILED",
                "error_type": type(exc).__name__,
                "execution_allowed": False, "real_orders_sent": False}

    result = collect_independent_public_btc_run(
        now=now, database_url=url, connect=connect
    )
    return {**result, "recovery_trigger": "freshness_watchdog",
            "historical_backfill": False,
            "execution_allowed": False, "real_orders_sent": False}


def start_independent_public_btc_collector():
    """Start the independent public-venue collector on UTC :10/:25/:40/:55."""
    if not validation_database_url():
        print("independent_public_btc_collector_disabled DATABASE_URL_NOT_CONFIGURED",
              flush=True)
        return None

    def worker():
        while True:
            now = _utc()
            catchup_slot = startup_catchup_slot(now)
            if catchup_slot is not None:
                try:
                    already_recorded = scheduled_slot_already_recorded(catchup_slot)
                    if already_recorded:
                        print(json.dumps({
                            "event": "independent_public_btc_catchup_skipped",
                            "scheduled_for_utc": catchup_slot.isoformat(),
                            "reason": "slot_already_recorded",
                        }), flush=True)
                    else:
                        result = collect_independent_public_btc_run(now=now)
                        print("independent_public_btc_catchup", json.dumps(result, default=str),
                              flush=True)
                except Exception as exc:
                    print(json.dumps({
                        "event": "independent_public_btc_catchup_check_failed",
                        "scheduled_for_utc": catchup_slot.isoformat(),
                        "error_type": type(exc).__name__,
                        "execution_allowed": False,
                        "real_orders_sent": False,
                    }), flush=True)

            delay = seconds_until_next_slot()
            print(json.dumps({
                "event": "independent_public_btc_collector_waiting",
                "next_run_in_seconds": round(delay, 1),
                "schedule_minutes_utc": COLLECTION_MINUTES_UTC,
            }), flush=True)
            time.sleep(delay)
            result = collect_independent_public_btc_run()
            print("independent_public_btc_collection", json.dumps(result, default=str),
                  flush=True)

    print("independent_public_btc_collector_starting", flush=True)
    thread = threading.Thread(target=worker, name="independent-public-btc-collector",
                              daemon=True)
    thread.start()
    return thread
