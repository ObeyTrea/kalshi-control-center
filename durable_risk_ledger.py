"""PostgreSQL-backed durable risk ledger for Kalshi live-order safety.

The service filesystem is not a source of truth. This ledger stores reservations
in managed PostgreSQL and fails closed when the database is unavailable.
"""
from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import urlsplit


class DurableLedgerConfigError(ValueError):
    pass


class PostgresDailyRiskLedger:
    """Atomic, conservative reservation ledger backed by PostgreSQL.

    Reservations are never automatically released. Unknown outcomes therefore
    remain charged against risk until an operator reconciles them explicitly.
    """

    ADVISORY_LOCK_ID = 74192831

    def __init__(self, database_url: str, connect=None):
        parsed = urlsplit((database_url or "").strip())
        if parsed.scheme not in ("postgres", "postgresql") or not parsed.hostname:
            raise DurableLedgerConfigError("LIVE_RISK_DB must be a PostgreSQL connection URL.")
        if not parsed.username or not parsed.password:
            raise DurableLedgerConfigError("PostgreSQL URL must include database credentials.")
        self.database_url = database_url.strip()
        self._connect_override = connect
        self._initialize()

    def _connect(self):
        if self._connect_override is not None:
            return self._connect_override(self.database_url)
        try:
            import psycopg
        except ImportError:
            raise RuntimeError("psycopg is required for PostgreSQL LIVE_RISK_DB.") from None
        return psycopg.connect(self.database_url, sslmode="require", connect_timeout=8)

    def _initialize(self):
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS kalshi_live_risk_reservations (
                    client_order_id TEXT PRIMARY KEY,
                    ticker TEXT NOT NULL,
                    reserved_cents INTEGER NOT NULL CHECK (reserved_cents > 0),
                    risk_day DATE NOT NULL,
                    state TEXT NOT NULL DEFAULT 'reserved'
                        CHECK (state IN ('reserved','accepted','unknown','reconciled')),
                    exchange_order_id TEXT,
                    filled_count NUMERIC(18, 2) NOT NULL DEFAULT 0,
                    remaining_count NUMERIC(18, 2),
                    response_json JSONB,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS kalshi_live_risk_day_idx
                ON kalshi_live_risk_reservations (risk_day)
            """)

            # Initialize every application-owned Postgres table in one idempotent
            # migration path. This runs when /api/live-ledger/status is checked,
            # so an operator does not need to wait for a prediction to create tables.
            conn.execute("""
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
            conn.execute("""
                CREATE INDEX IF NOT EXISTS btc_signal_observations_settlement_idx
                ON btc_signal_observations (settlement_source, settlement_outcome)
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS btc_signal_observations_time_idx
                ON btc_signal_observations (generated_at_utc)
            """)
            conn.execute("""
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
            conn.execute("""
                CREATE INDEX IF NOT EXISTS btc_reference_benchmark_time_idx
                ON btc_reference_benchmark_observations (generated_at_utc)
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS kalshi_application_schema (
                    version INTEGER PRIMARY KEY,
                    description TEXT NOT NULL,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            conn.execute("""
                INSERT INTO kalshi_application_schema (version, description)
                VALUES (1, 'Initialize BTC observations, independent benchmark, and durable risk ledger')
                ON CONFLICT (version) DO NOTHING
            """)

    def committed_today(self) -> int:
        with self._connect() as conn:
            row = conn.execute("""
                SELECT COALESCE(SUM(reserved_cents), 0)
                FROM kalshi_live_risk_reservations
                WHERE risk_day = (now() AT TIME ZONE 'UTC')::date
            """).fetchone()
        return int(row[0])

    def reserve(self, client_order_id: str, ticker: str, cents: int, daily_cap: int) -> None:
        if not client_order_id or not ticker or isinstance(cents, bool) or cents <= 0:
            raise ValueError("Invalid durable risk reservation.")
        with self._connect() as conn:
            # Serialize all reserve transactions so concurrent web requests cannot
            # both pass the daily/lifetime caps based on stale SUM() values.
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (self.ADVISORY_LOCK_ID,))
            row = conn.execute("""
                SELECT COALESCE(SUM(reserved_cents), 0)
                FROM kalshi_live_risk_reservations
                WHERE risk_day = (now() AT TIME ZONE 'UTC')::date
            """).fetchone()
            used_today = int(row[0])
            lifetime_row = conn.execute("""
                SELECT COALESCE(SUM(reserved_cents), 0)
                FROM kalshi_live_risk_reservations
            """).fetchone()
            used_lifetime = int(lifetime_row[0])
            if used_today + cents > daily_cap:
                from kalshi_live import RiskLimitError
                raise RiskLimitError(
                    f"Daily committed-risk cap would be exceeded ({used_today}+{cents}>{daily_cap} cents)"
                )
            if used_lifetime + cents > 200:
                from kalshi_live import RiskLimitError
                raise RiskLimitError("Conservative lifetime exposure reserve is exhausted.")
            # A duplicate ID raises a unique-key error; it is never silently reused.
            conn.execute("""
                INSERT INTO kalshi_live_risk_reservations
                    (client_order_id, ticker, reserved_cents, risk_day, state)
                VALUES (%s, %s, %s, (now() AT TIME ZONE 'UTC')::date, 'reserved')
            """, (client_order_id, ticker, cents))

    def reconciliation_candidates(self, limit: int = 100) -> list[dict]:
        """Return durable, nonterminal reservations for read-only restart recovery."""
        bounded = min(max(int(limit), 1), 500)
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT client_order_id, ticker, reserved_cents, state,
                       exchange_order_id, filled_count, remaining_count,
                       response_json
                FROM kalshi_live_risk_reservations
                WHERE state <> 'reconciled'
                ORDER BY created_at ASC
                LIMIT %s
            """, (bounded,)).fetchall()
        return [
            {
                "client_order_id": row[0], "ticker": row[1],
                "reserved_cents": int(row[2]), "state": row[3],
                "exchange_order_id": row[4],
                "filled_count": str(row[5]),
                "remaining_count": None if row[6] is None else str(row[6]),
                "response_json": row[7],
            }
            for row in rows
        ]

    def mark_outcome(self, client_order_id: str, state: str, exchange_order_id: str | None = None,
                     filled_count: str = "0", remaining_count: str | None = None,
                     response_json: dict | None = None) -> None:
        if state not in {"accepted", "unknown", "reconciled"}:
            raise ValueError("Invalid reservation state.")
        import json
        with self._connect() as conn:
            result = conn.execute("""
                UPDATE kalshi_live_risk_reservations
                SET state=%s, exchange_order_id=%s, filled_count=%s,
                    remaining_count=%s, response_json=%s::jsonb, updated_at=now()
                WHERE client_order_id=%s
            """, (state, exchange_order_id, filled_count, remaining_count,
                  json.dumps(response_json) if response_json is not None else None,
                  client_order_id))
            if result.rowcount != 1:
                raise KeyError("Unknown client_order_id; reservation was not found.")
