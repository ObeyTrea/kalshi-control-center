"""Independent multi-venue BTC reference benchmark (research-only).

This synthetic reference is an equal-weight median of public BTC/USD spot
snapshots. It is NOT CF-BRTI, not an exchange settlement value, and never
authorizes or submits orders.
"""
from __future__ import annotations

import json
import math
import os
import time
import urllib.request
from datetime import datetime, timezone

from btc_storage import validation_database_url

BENCHMARK_ID = "OPEN_BTC_USD_MEDIAN"
BENCHMARK_VERSION = "1.0.0"
MAX_COINBASE_AGE_SECONDS = 180
MAX_CROSS_VENUE_DISPERSION_BPS = 75.0
MIN_VALID_VENUES = 2
USER_AGENT = "Kalshi-Control-Center/1.0"

VENUE_URLS = {
    "coinbase": "https://api.exchange.coinbase.com/products/BTC-USD/ticker",
    "kraken": "https://api.kraken.com/0/public/Ticker?pair=XBTUSD",
    "bitstamp": "https://www.bitstamp.net/api/v2/ticker/btcusd",
    "gemini": "https://api.gemini.com/v1/pubticker/btcusd",
}


class ReferenceBenchmarkError(RuntimeError):
    pass


def _iso_utc(value):
    return datetime.fromtimestamp(float(value), timezone.utc).isoformat()


def _number(value):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) and result > 0 else None


def parse_venue_price(venue, payload):
    """Extract a positive BTC/USD spot price from a supported public response."""
    try:
        if venue == "coinbase":
            price = _number(payload.get("price"))
            stamp = payload.get("time")
            parsed_time = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() if isinstance(stamp, str) else None
            return price, parsed_time
        if venue == "kraken":
            result = payload.get("result") or {}
            row = next(iter(result.values()), {})
            close = row.get("c") or []
            return (_number(close[0]) if close else None), None
        if venue == "bitstamp":
            return _number(payload.get("last")), None
        if venue == "gemini":
            return _number(payload.get("last")), None
    except (AttributeError, TypeError, ValueError, IndexError, StopIteration):
        return None, None
    return None, None


def _get_json(url, timeout=10):
    request = urllib.request.Request(url, headers={
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    })
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def build_reference_benchmark(http_get=None, now=None):
    """Build a point-in-time median snapshot; source failures fail closed."""
    now = time.time() if now is None else float(now)
    if not math.isfinite(now) or now <= 0:
        raise ReferenceBenchmarkError("Invalid benchmark clock.")
    getter = http_get or _get_json
    observations = []
    errors = {}
    for venue, url in VENUE_URLS.items():
        retrieved = time.time()
        try:
            payload = getter(url)
            retrieved = time.time()
            price, source_time = parse_venue_price(venue, payload)
            if price is None:
                raise ValueError("price missing or invalid")
            if source_time is not None:
                age = now - source_time
                if age < -30 or age > MAX_COINBASE_AGE_SECONDS:
                    raise ValueError("Coinbase ticker timestamp is stale or in the future")
            observations.append({
                "venue": venue,
                "price_usd": price,
                "source_timestamp_utc": _iso_utc(source_time) if source_time is not None else None,
                "retrieved_at_utc": _iso_utc(retrieved),
            })
        except Exception as exc:
            errors[venue] = type(exc).__name__

    prices = sorted(item["price_usd"] for item in observations)
    if len(prices) < MIN_VALID_VENUES:
        raise ReferenceBenchmarkError(
            f"Only {len(prices)} valid venues; at least {MIN_VALID_VENUES} are required."
        )
    middle = len(prices) // 2
    median = prices[middle] if len(prices) % 2 else (prices[middle - 1] + prices[middle]) / 2
    dispersion_bps = ((prices[-1] - prices[0]) / median) * 10000
    quality = "PASS" if dispersion_bps <= MAX_CROSS_VENUE_DISPERSION_BPS else "DEGRADED"
    generated = _iso_utc(now)
    return {
        "benchmark_id": BENCHMARK_ID,
        "benchmark_version": BENCHMARK_VERSION,
        "methodology": "Equal-weight median of available public BTC/USD venue spot snapshots",
        "generated_at_utc": generated,
        "benchmark_price_usd": median,
        "valid_venue_count": len(observations),
        "observations": observations,
        "cross_venue_dispersion_bps": round(dispersion_bps, 4),
        "max_allowed_dispersion_bps": MAX_CROSS_VENUE_DISPERSION_BPS,
        "quality_status": quality,
        "usable_for_research": quality == "PASS",
        "source_errors": errors,
        "settlement_basis": "NOT CF-BRTI AND NOT A KALSHI SETTLEMENT SOURCE",
        "execution_allowed": False,
        "real_orders_sent": False,
        "warning": (
            "Synthetic research reference only. It is not licensed CF-BRTI, "
            "does not reproduce the Kalshi settlement methodology, is not a "
            "calibrated forecast, and cannot authorize trading."
        ),
    }


def record_reference_snapshot(snapshot, database_url=None, connect=None):
    """Persist immutable benchmark snapshots to the dedicated validation database."""
    url = database_url if database_url is not None else validation_database_url()
    if not url or not url.startswith(("postgres://", "postgresql://")):
        return False
    if connect is None:
        import psycopg
        connect = psycopg.connect
    if snapshot.get("benchmark_id") != BENCHMARK_ID or not snapshot.get("generated_at_utc"):
        raise ValueError("Invalid reference benchmark snapshot.")
    payload = json.dumps(snapshot, separators=(",", ":"), allow_nan=False)
    with connect(url) as db:
        with db.cursor() as cur:
            # Serialize first-time benchmark-table DDL across app workers.
            cur.execute("SELECT pg_advisory_xact_lock(867530917)")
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
            cur.execute("""
                INSERT INTO btc_reference_benchmark_observations
                    (benchmark_id, benchmark_version, generated_at_utc,
                     benchmark_price_usd, quality_status, snapshot_json)
                VALUES (%s,%s,%s,%s,%s,%s::jsonb)
                ON CONFLICT (benchmark_id, benchmark_version, generated_at_utc) DO NOTHING
            """, (
                snapshot["benchmark_id"], snapshot["benchmark_version"],
                snapshot["generated_at_utc"], snapshot["benchmark_price_usd"],
                snapshot["quality_status"], payload,
            ))
    return True


def benchmark_storage_status(database_url=None, connect=None):
    url = database_url if database_url is not None else validation_database_url()
    if not url or not url.startswith(("postgres://", "postgresql://")):
        return {"configured": False, "stored_snapshots": 0, "execution_allowed": False}
    if connect is None:
        import psycopg
        connect = psycopg.connect
    with connect(url) as db:
        with db.cursor() as cur:
            cur.execute("""
                SELECT COUNT(*), COUNT(*) FILTER (WHERE quality_status = 'PASS')
                FROM btc_reference_benchmark_observations
                WHERE benchmark_id = %s AND benchmark_version = %s
            """, (BENCHMARK_ID, BENCHMARK_VERSION))
            total, passing = cur.fetchone()
    return {
        "configured": True,
        "stored_snapshots": int(total or 0),
        "passing_quality_snapshots": int(passing or 0),
        "benchmark_id": BENCHMARK_ID,
        "benchmark_version": BENCHMARK_VERSION,
        "execution_allowed": False,
    }
