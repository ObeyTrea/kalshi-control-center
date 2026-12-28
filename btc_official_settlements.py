"""Import official Kalshi KXBTC15M settlement labels into a separate research table.

This collector is read-only. It never creates, edits, or cancels orders and never
writes settlement labels into the prediction-observation table.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

BASE = "https://external-api.kalshi.com/trade-api/v2"
SERIES = "KXBTC15M"
PAGE_SIZE = 1000
SETTLEMENT_REFRESH_SECONDS = 15 * 60
USER_AGENT = "BTC-Sentinel-Official-Settlement-Collector/1.0"


def _db_url():
    from btc_storage import validation_database_url
    return validation_database_url()


def _fetch_page(path, params):
    query = urllib.parse.urlencode(params)
    request = urllib.request.Request(
        BASE + path + "?" + query,
        headers={"Accept": "application/json", "User-Agent": USER_AGENT},
        method="GET",
    )
    for attempt in range(5):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code != 429 and not 500 <= exc.code < 600:
                raise
            if attempt == 4:
                raise
            time.sleep(min(2 ** attempt, 16))
        except (TimeoutError, urllib.error.URLError):
            if attempt == 4:
                raise
            time.sleep(min(2 ** attempt, 16))
    raise RuntimeError("Kalshi page fetch exhausted retries")


def _ensure_table(cur):
    # Serialize first-time settlement-table DDL across app workers.
    cur.execute("SELECT pg_advisory_xact_lock(867530918)")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS btc_official_market_settlements (
            market_ticker TEXT PRIMARY KEY,
            series_ticker TEXT NOT NULL,
            event_ticker TEXT,
            market_status TEXT NOT NULL,
            official_result TEXT NOT NULL CHECK (official_result IN ('yes','no')),
            settlement_ts TIMESTAMPTZ NOT NULL,
            source_endpoint TEXT NOT NULL,
            retrieved_at_utc TIMESTAMPTZ NOT NULL,
            raw_market_json JSONB NOT NULL
        )
    """)
    cur.execute("""
        CREATE INDEX IF NOT EXISTS btc_official_settlements_time_idx
        ON btc_official_market_settlements (settlement_ts, market_ticker)
    """)


def _collect_endpoint(path, database_url, connect):
    cursor = None
    seen_cursors = set()
    page_count = 0
    stored = 0
    skipped = 0
    while True:
        params = {"series_ticker": SERIES, "limit": PAGE_SIZE}
        if path == "/markets":
            params["status"] = "settled"
        if cursor:
            if cursor in seen_cursors:
                raise RuntimeError("Kalshi returned a repeated pagination cursor")
            seen_cursors.add(cursor)
            params["cursor"] = cursor
        payload = _fetch_page(path, params)
        markets = payload.get("markets", [])
        now = datetime.now(timezone.utc)
        with connect(database_url) as db:
            with db.cursor() as cur:
                _ensure_table(cur)
                for market in markets:
                    ticker = market.get("ticker")
                    result = str(market.get("result", "")).lower()
                    settled_at = market.get("settlement_ts")
                    # Kalshi's list filter uses "settled", but the response
                    # lifecycle status can be "determined". The official result
                    # plus settlement timestamp are the authoritative settled label.
                    status = str(market.get("status", "")).lower() or "unknown"
                    if (not isinstance(ticker, str) or not ticker.startswith(SERIES + "-")
                            or result not in ("yes", "no") or not settled_at):
                        skipped += 1
                        continue
                    raw = json.dumps(market, separators=(",", ":"), allow_nan=False)
                    cur.execute("""
                        INSERT INTO btc_official_market_settlements
                            (market_ticker, series_ticker, event_ticker,
                             market_status, official_result, settlement_ts,
                             source_endpoint, retrieved_at_utc, raw_market_json)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
                        ON CONFLICT (market_ticker) DO UPDATE SET
                            event_ticker = EXCLUDED.event_ticker,
                            market_status = EXCLUDED.market_status,
                            official_result = EXCLUDED.official_result,
                            settlement_ts = EXCLUDED.settlement_ts,
                            source_endpoint = EXCLUDED.source_endpoint,
                            retrieved_at_utc = EXCLUDED.retrieved_at_utc,
                            raw_market_json = EXCLUDED.raw_market_json
                    """, (ticker, SERIES, market.get("event_ticker"), status,
                          result, settled_at, path, now, raw))
                    stored += 1
        page_count += 1
        print("btc_official_settlement_page", path, page_count,
              "markets", len(markets), "upserted", stored,
              "skipped", skipped, flush=True)
        cursor = payload.get("cursor")
        if not cursor:
            break
        if page_count > 10000:
            raise RuntimeError("Pagination safety limit exceeded")
    return {"pages": page_count, "upserted": stored, "skipped": skipped}


def _backfill_observations(database_url, connect):
    """Attach official outcomes only to matching recorded prediction observations."""
    with connect(database_url) as db:
        with db.cursor() as cur:
            # Use the same transaction lock as record_observation() so concurrent
            # startup/backfill and hourly collection cannot race on first-time DDL.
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
                UPDATE btc_signal_observations AS observation
                SET settlement_outcome = settlement.official_result,
                    settlement_source = 'KALSHI_OFFICIAL',
                    settled_at_utc = settlement.settlement_ts
                FROM btc_official_market_settlements AS settlement
                WHERE observation.market_ticker = settlement.market_ticker
                  AND (
                    observation.settlement_outcome IS DISTINCT FROM settlement.official_result
                    OR observation.settlement_source IS DISTINCT FROM 'KALSHI_OFFICIAL'
                    OR observation.settled_at_utc IS DISTINCT FROM settlement.settlement_ts
                  )
            """)
            updated = max(int(getattr(cur, "rowcount", 0) or 0), 0)
    from btc_validation import validation_status
    validation = validation_status(database_url=database_url, connect=connect)
    return {"updated_observations": updated, "validation": validation}


def import_official_settlements(database_url=None, connect=None):
    """Import recent settlements and backfill labels; historical archive runs until 500 rows exist."""
    url = database_url or _db_url()
    if not url:
        return {"status": "DATABASE_UNAVAILABLE", "execution_allowed": False}
    if connect is None:
        import psycopg
        connect = psycopg.connect

    lock_db = connect(url)
    try:
        with lock_db.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_lock(867530915)")
            locked = cur.fetchone()[0]
        if not locked:
            return {"status": "ALREADY_RUNNING", "execution_allowed": False}

        with connect(url) as db:
            with db.cursor() as cur:
                _ensure_table(cur)
                cur.execute("""
                    SELECT COUNT(*) FROM btc_official_market_settlements
                    WHERE series_ticker=%s
                """, (SERIES,))
                existing_count = int(cur.fetchone()[0] or 0)

        live = None
        historical = None
        errors = {}
        try:
            live = _collect_endpoint("/markets", url, connect)
        except Exception as exc:
            errors["live_endpoint"] = {"error": type(exc).__name__,
                                       "http_status": getattr(exc, "code", None)}

        # The archive is a one-time backfill. Once 500 official outcomes are
        # present, do not hammer the historical endpoint on every restart.
        if existing_count < 500:
            try:
                historical = _collect_endpoint("/historical/markets", url, connect)
            except Exception as exc:
                errors["historical_endpoint"] = {"error": type(exc).__name__,
                                                  "http_status": getattr(exc, "code", None)}
        else:
            historical = {"status": "SKIPPED_ARCHIVE_ALREADY_POPULATED",
                          "existing_official_outcomes": existing_count}

        observation_backfill = None
        try:
            observation_backfill = _backfill_observations(url, connect)
        except Exception as exc:
            errors["observation_backfill"] = {"error": type(exc).__name__}

        with connect(url) as db:
            with db.cursor() as cur:
                _ensure_table(cur)
                cur.execute("""
                    SELECT COUNT(*), MIN(settlement_ts), MAX(settlement_ts),
                           COUNT(*) FILTER (WHERE official_result='yes'),
                           COUNT(*) FILTER (WHERE official_result='no')
                    FROM btc_official_market_settlements
                    WHERE series_ticker=%s
                """, (SERIES,))
                total, first_ts, last_ts, yes_count, no_count = cur.fetchone()

        return {
            "status": "PARTIAL" if errors else "IMPORTED",
            "series_ticker": SERIES,
            "official_settlements": int(total or 0),
            "yes_outcomes": int(yes_count or 0),
            "no_outcomes": int(no_count or 0),
            "first_settlement_utc": first_ts.isoformat() if first_ts else None,
            "last_settlement_utc": last_ts.isoformat() if last_ts else None,
            "live_endpoint": live,
            "historical_endpoint": historical,
            "observation_backfill": observation_backfill,
            "errors": errors,
            "execution_allowed": False,
        }
    finally:
        try:
            with lock_db.cursor() as cur:
                cur.execute("SELECT pg_advisory_unlock(867530915)")
        finally:
            lock_db.close()


def settlement_import_status(database_url=None, connect=None):
    url = database_url or _db_url()
    if not url:
        return {"status": "DATABASE_UNAVAILABLE", "official_settlements": 0}
    if connect is None:
        import psycopg
        connect = psycopg.connect
    with connect(url) as db:
        with db.cursor() as cur:
            _ensure_table(cur)
            cur.execute("""
                SELECT COUNT(*), MIN(settlement_ts), MAX(settlement_ts),
                       COUNT(*) FILTER (WHERE official_result='yes'),
                       COUNT(*) FILTER (WHERE official_result='no')
                FROM btc_official_market_settlements
                WHERE series_ticker=%s
            """, (SERIES,))
            total, first_ts, last_ts, yes_count, no_count = cur.fetchone()
    return {
        "status": "OK",
        "series_ticker": SERIES,
        "official_settlements": int(total or 0),
        "yes_outcomes": int(yes_count or 0),
        "no_outcomes": int(no_count or 0),
        "first_settlement_utc": first_ts.isoformat() if first_ts else None,
        "last_settlement_utc": last_ts.isoformat() if last_ts else None,
        "execution_allowed": False,
    }


def settlement_refresh_delay(status):
    """Refresh official labels each quarter-hour; retry transient contention/errors sooner."""
    if status == "ALREADY_RUNNING":
        return 60
    if status == "PARTIAL":
        return 300
    return SETTLEMENT_REFRESH_SECONDS


def _settle_paper_trades_after_import(import_result, settle=None):
    """Settle paper fills only after official Kalshi outcomes have been stored."""
    if not isinstance(import_result, dict) or import_result.get("status") not in ("IMPORTED", "PARTIAL"):
        return {"status": "SKIPPED_NO_OFFICIAL_IMPORT", "settled": 0,
                "real_order_sent": False}
    if settle is None:
        from paper_automation import settle_official_paper_trades
        settle = settle_official_paper_trades
    result = settle()
    if not isinstance(result, dict):
        raise TypeError("Paper settlement lifecycle returned an invalid result")
    return result

def start_official_settlement_collector():
    """Initialize storage at startup, then refresh official labels every 15 minutes."""
    database_url = _db_url()
    if not database_url:
        print("btc_official_settlement_collector_disabled DATABASE_URL_NOT_CONFIGURED", flush=True)
        return

    from urllib.parse import urlsplit
    database_name = urlsplit(database_url).path.lstrip("/").split("/", 1)[0] or "default"

    def worker():
        while True:
            try:
                import psycopg
                with psycopg.connect(database_url, connect_timeout=10) as db:
                    with db.cursor() as cur:
                        _ensure_table(cur)
                print("btc_official_settlement_storage_ready", "database", database_name, flush=True)
                result = import_official_settlements(database_url=database_url, connect=lambda url: psycopg.connect(url, connect_timeout=10))
                print("btc_official_settlement_import", json.dumps(result, default=str), flush=True)
                if result.get("status") in ("IMPORTED", "PARTIAL"):
                    try:
                        paper_settlement = _settle_paper_trades_after_import(result)
                        print("btc_official_paper_lifecycle_settlement",
                              json.dumps(paper_settlement, default=str), flush=True)
                    except Exception as settlement_exc:
                        # Preserve the official import loop if the paper lifecycle
                        # is temporarily unavailable; the next refresh retries it.
                        print("btc_official_paper_lifecycle_settlement_error",
                              type(settlement_exc).__name__, flush=True)
                delay = settlement_refresh_delay(result.get("status"))
            except Exception as exc:
                # Never log connection strings, request URLs, or market payloads.
                print("btc_official_settlement_import_error", type(exc).__name__, getattr(exc, "code", ""), flush=True)
                delay = 300
            print("btc_official_settlement_next_refresh_seconds", delay, flush=True)
            time.sleep(delay)

    import threading
    print("btc_official_settlement_collector_starting DATABASE_URL_CONFIGURED", flush=True)
    threading.Thread(target=worker, name="btc-official-settlement-import", daemon=True).start()
