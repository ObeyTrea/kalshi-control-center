"""Read-only joined health view for the shared BTC, paper, and account pipelines.

The market observation and paper lifecycle are linked by market ticker and
creation-time proximity. Actual account history is summarized independently;
the books are never netted or written by this module.
"""
from __future__ import annotations

from btc_storage import validation_database_url


def _iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def _safe_score(value):
    try:
        score = int(value)
    except (TypeError, ValueError):
        return None
    return score if 1 <= score <= 999 else None


def connected_pipeline_status(database_url=None, connect=None):
    """Return a single read-only snapshot joining shared signals to paper orders."""
    url = database_url if database_url is not None else validation_database_url()
    base = {
        "execution_allowed": False,
        "real_orders_sent": False,
        "books_remain_separate": True,
        "actual_account_access": "READ_ONLY",
        "paper_fill_writer": "EXISTING_RENDER_PAPER_LIFECYCLE",
    }
    if not url:
        return {**base, "status": "DATABASE_UNAVAILABLE",
                "connected": False}

    if connect is None:
        import psycopg
        connect = psycopg.connect

    try:
        with connect(url) as db:
            with db.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY")
                cur.execute("""
                    SELECT observation_id, market_ticker, generated_at_utc,
                           candidate_side,
                           prediction_json->>'signal_strength_score',
                           prediction_json->>'quote_snapshot_observed_at_utc'
                    FROM btc_signal_observations
                    ORDER BY generated_at_utc DESC
                    LIMIT 1
                """)
                signal = cur.fetchone()

                cur.execute("""
                    SELECT
                      (SELECT COUNT(*) FROM btc_paper_orders),
                      (SELECT COUNT(*) FROM btc_paper_fills),
                      (SELECT COALESCE(SUM(all_in_cost_cents), 0)
                         FROM btc_paper_fills),
                      (SELECT MAX(filled_at) FROM btc_paper_fills),
                      (SELECT COUNT(*) FROM btc_paper_orders
                         WHERE status IN ('PENDING','PARTIALLY_FILLED'))
                """)
                paper = cur.fetchone()

                cur.execute("""
                    SELECT COUNT(*),
                           COUNT(*) FILTER (WHERE matched.observation_id IS NOT NULL)
                    FROM btc_paper_orders AS paper_order
                    LEFT JOIN LATERAL (
                        SELECT observation_id
                        FROM btc_signal_observations AS observation
                        WHERE observation.market_ticker = paper_order.ticker
                          AND ABS(EXTRACT(EPOCH FROM
                              (observation.generated_at_utc - paper_order.created_at))) <= 2
                        ORDER BY ABS(EXTRACT(EPOCH FROM
                            (observation.generated_at_utc - paper_order.created_at)))
                        LIMIT 1
                    ) AS matched ON TRUE
                """)
                linkage = cur.fetchone()

                cur.execute("""
                    SELECT sync_id, started_at_utc, completed_at_utc,
                           coverage_complete, pagination_complete,
                           account_scope, scope_note
                    FROM kalshi_account_history_sync_runs
                    ORDER BY completed_at_utc DESC NULLS LAST
                    LIMIT 1
                """)
                account_sync = cur.fetchone()

                cur.execute("""
                    SELECT record_type, COUNT(*), MAX(fetched_at_utc)
                    FROM kalshi_account_history_records
                    GROUP BY record_type
                    ORDER BY record_type
                """)
                account_counts = cur.fetchall()

        latest_signal = None
        if signal:
            latest_signal = {
                "observation_id": int(signal[0]),
                "market_ticker": signal[1],
                "generated_at_utc": _iso(signal[2]),
                "candidate_side": signal[3],
                "signal_strength_score": _safe_score(signal[4]),
                "signal_strength_scale": "1-999 ranking score; not probability or percentage",
                "quote_snapshot_observed_at_utc": signal[5],
            }

        latest_sync = None
        if account_sync:
            latest_sync = {
                "sync_id": str(account_sync[0]) if account_sync[0] is not None else None,
                "started_at_utc": _iso(account_sync[1]),
                "completed_at_utc": _iso(account_sync[2]),
                "coverage_complete": bool(account_sync[3]),
                "pagination_complete": bool(account_sync[4]),
                "account_scope": account_sync[5],
                "scope_note": account_sync[6],
            }

        account_records = {
            str(row[0]): {"count": int(row[1]), "latest_fetched_at_utc": _iso(row[2])}
            for row in account_counts
        }
        order_count = int(paper[0] or 0) if paper else 0
        fill_count = int(paper[1] or 0) if paper else 0
        linked_count = int(linkage[1] or 0) if linkage else 0
        total_linkage_count = int(linkage[0] or 0) if linkage else 0

        return {
            **base,
            "status": "CONNECTED",
            "connected": True,
            "shared_market_observation": latest_signal,
            "paper": {
                "order_count": order_count,
                "fill_count": fill_count,
                "filled_all_in_cost_cents": int(paper[2] or 0) if paper else 0,
                "latest_fill_at_utc": _iso(paper[3]) if paper else None,
                "pending_or_partial_orders": int(paper[4] or 0) if paper else 0,
                "orders_linked_to_source_observation": linked_count,
                "orders_without_source_observation_match": max(0, total_linkage_count - linked_count),
                "link_rule": "same market ticker and generated/created timestamps within 2 seconds",
                "paper_entry_signal_strength_range": {"minimum": 1, "maximum": 999},
            },
            "actual_account": {
                "latest_sync": latest_sync,
                "record_counts": account_records,
                "coverage_complete": bool(latest_sync and latest_sync["coverage_complete"]),
                "pagination_complete": bool(latest_sync and latest_sync["pagination_complete"]),
            },
        }
    except Exception as exc:
        return {**base, "status": "CONNECTED_STATUS_UNAVAILABLE",
                "connected": False, "error_type": type(exc).__name__}
