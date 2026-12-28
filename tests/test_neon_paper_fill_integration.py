"""Real PostgreSQL integration tests for the Neon paper-fill lifecycle.

CI supplies TEST_DATABASE_URL pointing at an ephemeral PostgreSQL service.
These tests never connect to the user's Neon production database.
"""
import os
import unittest
import uuid

import psycopg

from neon_paper_fill_lifecycle import ExecutableQuote, PaperFillLifecycle


DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "").strip()


@unittest.skipUnless(DATABASE_URL.startswith(("postgres://", "postgresql://")),
                     "TEST_DATABASE_URL is not configured")
class NeonPaperFillIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = "integration-" + uuid.uuid4().hex
        with psycopg.connect(DATABASE_URL) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS public.paper_trade_ledger (
                    source_store TEXT NOT NULL,
                    local_trade_id BIGINT NOT NULL,
                    ticker TEXT NOT NULL,
                    side TEXT NOT NULL,
                    price_cents INTEGER NOT NULL,
                    quantity INTEGER NOT NULL,
                    cost_cents INTEGER NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL,
                    settled BOOLEAN NOT NULL DEFAULT FALSE,
                    pnl_cents INTEGER NOT NULL DEFAULT 0,
                    fee_cents INTEGER NOT NULL DEFAULT 0,
                    slippage_cents INTEGER NOT NULL DEFAULT 0,
                    contract_cost_cents INTEGER NOT NULL DEFAULT 0,
                    settled_at TIMESTAMPTZ,
                    mirrored_at TIMESTAMPTZ,
                    UNIQUE(source_store, local_trade_id)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS public.btc_signal_observations (
                    candidate_side TEXT
                )
            """)
        cls.lifecycle = PaperFillLifecycle(
            database_url=DATABASE_URL, source_store=cls.source,
            max_quote_age_seconds=15)

    def setUp(self):
        with psycopg.connect(DATABASE_URL) as db:
            db.execute("DELETE FROM public.btc_paper_orders WHERE source_store=%s",
                       (self.source,))
            db.execute("DELETE FROM public.paper_trade_ledger WHERE source_store=%s",
                       (self.source,))
        self.ticker = "INTEGRATION-" + uuid.uuid4().hex[:20]
        self.order = self.lifecycle.create_order(
            self.ticker, "yes", 3, created_at=1000, expires_at=1100,
            fee_cents=1, slippage_cents=1)

    def quote(self, **overrides):
        fields = dict(ticker=self.ticker, captured_at=990,
                      yes_ask_cents=40, no_ask_cents=61,
                      yes_ask_depth=3, no_ask_depth=3,
                      settlement_at=1200)
        fields.update(overrides)
        return ExecutableQuote(**fields)

    def rows(self, sql, params=()):
        with psycopg.connect(DATABASE_URL) as db:
            return db.execute(sql, params).fetchall()

    def test_full_fill_mirrors_all_in_cost_and_filled_quantity(self):
        result = self.lifecycle.process_quote(
            self.order["order_id"], self.quote(), evaluated_at=995)
        self.assertEqual(result["status"], "FILLED")
        self.assertEqual(result["filled_qty"], 3)
        ledger = self.rows(
            "SELECT quantity,cost_cents,fee_cents,slippage_cents "
            "FROM public.paper_trade_ledger WHERE source_store=%s",
            (self.source,))
        self.assertEqual(ledger, [(3, 126, 3, 3)])
        self.assertFalse(result["real_orders_sent"])

    def test_partial_fill_then_second_distinct_snapshot_completes(self):
        first = self.lifecycle.process_quote(
            self.order["order_id"], self.quote(yes_ask_depth=1),
            evaluated_at=995)
        second = self.lifecycle.process_quote(
            self.order["order_id"], self.quote(captured_at=991, yes_ask_depth=2),
            evaluated_at=996)
        self.assertEqual(first["status"], "PARTIALLY_FILLED")
        self.assertEqual(first["filled_qty"], 1)
        self.assertEqual(second["status"], "FILLED")
        self.assertEqual(second["filled_qty"], 3)
        self.assertEqual(self.rows(
            "SELECT quantity,cost_cents FROM public.paper_trade_ledger "
            "WHERE source_store=%s", (self.source,)), [(3, 126)])

    def test_replaying_same_snapshot_does_not_duplicate_fill(self):
        first = self.lifecycle.process_quote(
            self.order["order_id"], self.quote(yes_ask_depth=1), evaluated_at=995)
        replay = self.lifecycle.process_quote(
            self.order["order_id"], self.quote(yes_ask_depth=1), evaluated_at=996)
        self.assertEqual(first["fill_id"], replay["fill_id"])
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(self.rows(
            "SELECT COUNT(*) FROM public.btc_paper_fills"), [(1,)])
        self.assertEqual(self.rows(
            "SELECT quantity FROM public.paper_trade_ledger WHERE source_store=%s",
            (self.source,)), [(1,)])

    def test_missing_stale_future_and_wrong_ticker_quotes_reject(self):
        cases = (
            (None, "missing"),
            (self.quote(captured_at=970), "stale"),
            (self.quote(captured_at=996), "follows"),
            (self.quote(ticker="OTHER"), "ticker"),
        )
        for quote, _label in cases:
            order = self.lifecycle.create_order(
                self.ticker + "-" + uuid.uuid4().hex[:5], "yes", 1,
                created_at=1000, expires_at=1100)
            result = self.lifecycle.process_quote(
                order["order_id"], quote, evaluated_at=997)
            self.assertEqual(result["status"], "REJECTED", _label)

    def test_expiry_closes_unfilled_order(self):
        self.assertEqual(self.lifecycle.expire(self.order["order_id"], 1100)["status"],
                         "EXPIRED")
        self.assertEqual(self.rows(
            "SELECT COUNT(*) FROM public.btc_paper_fills WHERE order_id=%s",
            (self.order["order_id"],)), [(0,)])

    def test_official_outcome_settles_only_filled_quantity(self):
        self.lifecycle.process_quote(
            self.order["order_id"], self.quote(yes_ask_depth=1), evaluated_at=995)
        result = self.lifecycle.mark_settled(self.ticker, "yes", settled_at=1201)
        self.assertEqual(result[0]["quantity"], 1)
        self.assertEqual(result[0]["pnl_cents"], 58)
        self.assertEqual(self.rows(
            "SELECT quantity,settled,pnl_cents FROM public.paper_trade_ledger "
            "WHERE source_store=%s", (self.source,)), [(1, True, 58)])

    def test_fill_and_event_rows_reject_update_and_delete(self):
        self.lifecycle.process_quote(
            self.order["order_id"], self.quote(), evaluated_at=995)
        with self.assertRaises(psycopg.Error):
            with psycopg.connect(DATABASE_URL) as db:
                db.execute("UPDATE public.btc_paper_fills SET quantity=99 "
                           "WHERE order_id=%s", (self.order["order_id"],))
        with self.assertRaises(psycopg.Error):
            with psycopg.connect(DATABASE_URL) as db:
                db.execute("DELETE FROM public.btc_paper_order_events "
                           "WHERE order_id=%s", (self.order["order_id"],))

    def test_transaction_rolls_back_fill_if_ledger_write_fails(self):
        with psycopg.connect(DATABASE_URL) as db:
            db.execute("""
                CREATE OR REPLACE FUNCTION public.test_fail_paper_ledger()
                RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN RAISE EXCEPTION 'injected ledger failure'; END; $$
            """)
            db.execute("""
                CREATE TRIGGER test_fail_paper_ledger
                BEFORE INSERT ON public.paper_trade_ledger
                FOR EACH ROW EXECUTE FUNCTION public.test_fail_paper_ledger()
            """)
        try:
            with self.assertRaises(psycopg.Error):
                self.lifecycle.process_quote(
                    self.order["order_id"], self.quote(), evaluated_at=995)
            self.assertEqual(self.rows(
                "SELECT status,filled_qty FROM public.btc_paper_orders "
                "WHERE order_id=%s", (self.order["order_id"],)),
                [("PENDING", 0)])
            self.assertEqual(self.rows(
                "SELECT COUNT(*) FROM public.btc_paper_fills WHERE order_id=%s",
                (self.order["order_id"],)), [(0,)])
        finally:
            with psycopg.connect(DATABASE_URL) as db:
                db.execute("DROP TRIGGER IF EXISTS test_fail_paper_ledger "
                           "ON public.paper_trade_ledger")
                db.execute("DROP FUNCTION IF EXISTS public.test_fail_paper_ledger()")


if __name__ == "__main__":
    unittest.main()
