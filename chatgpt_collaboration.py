"""Append-only ChatGPT research reviews sharing the Auto-Bot's Neon ledger.

ChatGPT reviews annotate recorded evidence; they never alter source observations,
paper trades, risk limits, or execution controls.
"""
from __future__ import annotations

import json
import os


TABLE_SQL = """
CREATE TABLE IF NOT EXISTS public.btc_chatgpt_reviews (
    review_id BIGSERIAL PRIMARY KEY,
    review_key TEXT NOT NULL UNIQUE,
    recorded_at_utc TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    observation_cutoff_utc TIMESTAMPTZ,
    market_ticker TEXT,
    source_observation_ids BIGINT[] NOT NULL DEFAULT '{}',
    reviewer TEXT NOT NULL DEFAULT 'ChatGPT',
    model_version TEXT,
    summary TEXT NOT NULL,
    findings_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    followup_actions_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    research_only BOOLEAN NOT NULL DEFAULT TRUE CHECK (research_only),
    execution_allowed BOOLEAN NOT NULL DEFAULT FALSE CHECK (NOT execution_allowed),
    real_orders_sent BOOLEAN NOT NULL DEFAULT FALSE CHECK (NOT real_orders_sent)
)
"""
INDEX_SQL = """
CREATE INDEX IF NOT EXISTS btc_chatgpt_reviews_recorded_at_idx
ON public.btc_chatgpt_reviews (recorded_at_utc DESC)
"""


def _database_url():
    from btc_storage import validation_database_url
    return validation_database_url()


def validate_review(review):
    """Validate a proposed ChatGPT annotation before any database write."""
    if not isinstance(review, dict):
        raise ValueError("Review must be an object.")
    key = str(review.get("review_key") or "").strip()
    summary = str(review.get("summary") or "").strip()
    if not key or len(key) > 200:
        raise ValueError("review_key is required and must be at most 200 characters.")
    if not summary or len(summary) > 4000:
        raise ValueError("summary is required and must be at most 4000 characters.")
    if review.get("execution_allowed") is True or review.get("real_orders_sent") is True:
        raise ValueError("ChatGPT research reviews cannot authorize or report real orders.")
    ticker = review.get("market_ticker")
    if ticker is not None and (not isinstance(ticker, str) or len(ticker) > 128):
        raise ValueError("market_ticker must be a string of at most 128 characters.")
    ids = review.get("source_observation_ids", [])
    if not isinstance(ids, list) or any(
        isinstance(value, bool) or not isinstance(value, int) or value <= 0
        for value in ids
    ):
        raise ValueError("source_observation_ids must be a list of positive integer IDs.")
    findings = review.get("findings", {})
    actions = review.get("followup_actions", [])
    try:
        findings_json = json.dumps(findings, separators=(",", ":"), allow_nan=False)
        actions_json = json.dumps(actions, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("findings and followup_actions must be valid JSON data.") from exc
    reviewer = str(review.get("reviewer") or "ChatGPT").strip()
    model_version = str(review.get("model_version") or "").strip() or None
    return {
        "review_key": key,
        "observation_cutoff_utc": review.get("observation_cutoff_utc"),
        "market_ticker": ticker,
        "source_observation_ids": ids,
        "reviewer": reviewer[:80] or "ChatGPT",
        "model_version": model_version[:120] if model_version else None,
        "summary": summary,
        "findings_json": findings_json,
        "followup_actions_json": actions_json,
    }


def ensure_review_store(database_url=None, connect=None):
    """Create the ChatGPT annotation table in the existing BTC research database."""
    url = database_url if database_url is not None else _database_url()
    if not url:
        return {"status": "DATABASE_UNAVAILABLE", "table": "btc_chatgpt_reviews"}
    if connect is None:
        import psycopg
        connect = psycopg.connect
    with connect(url) as db:
        with db.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(867530917)")
            cur.execute(TABLE_SQL)
            cur.execute(INDEX_SQL)
    return {
        "status": "READY",
        "table": "public.btc_chatgpt_reviews",
        "database": "shared BTC research ledger",
        "research_only": True,
        "execution_allowed": False,
        "real_orders_sent": False,
    }


def record_review(review, database_url=None, connect=None):
    """Append one idempotent ChatGPT review; source bot records remain untouched."""
    values = validate_review(review)
    url = database_url if database_url is not None else _database_url()
    if not url:
        raise RuntimeError("The shared BTC research database is not configured.")
    if connect is None:
        import psycopg
        connect = psycopg.connect
    ensure_review_store(url, connect)
    with connect(url) as db:
        with db.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.btc_chatgpt_reviews (
                    review_key, observation_cutoff_utc, market_ticker,
                    source_observation_ids, reviewer, model_version, summary,
                    findings_json, followup_actions_json
                )
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb)
                ON CONFLICT (review_key) DO NOTHING
                RETURNING review_id
                """,
                (
                    values["review_key"], values["observation_cutoff_utc"],
                    values["market_ticker"], values["source_observation_ids"],
                    values["reviewer"], values["model_version"], values["summary"],
                    values["findings_json"], values["followup_actions_json"],
                ),
            )
            row = cur.fetchone()
            if row:
                return {"status": "RECORDED", "review_id": int(row[0]),
                        "execution_allowed": False, "real_orders_sent": False}
            cur.execute(
                "SELECT review_id FROM public.btc_chatgpt_reviews WHERE review_key = %s",
                (values["review_key"],),
            )
            existing = cur.fetchone()
    return {"status": "ALREADY_RECORDED",
            "review_id": int(existing[0]) if existing else None,
            "execution_allowed": False, "real_orders_sent": False}
