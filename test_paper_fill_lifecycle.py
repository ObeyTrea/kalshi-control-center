import os
import tempfile
import unittest
from paper_fill_lifecycle import ExecutableQuote, PaperFillLifecycle


class PaperFillLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(delete=False)
        self.engine = PaperFillLifecycle(self.tmp.name, max_quote_age_seconds=15)

    def tearDown(self):
        os.unlink(self.tmp.name)

    def quote(self, **kw):
        values = dict(ticker="BTC-15M", captured_at=101, yes_ask_cents=40,
                      no_ask_cents=61, yes_ask_depth=10, no_ask_depth=10,
                      settlement_at=200)
        values.update(kw)
        return ExecutableQuote(**values)

    def test_full_fill_against_executable_ask_depth(self):
        order = self.engine.create_order("BTC-15M","yes",3,created_at=100,expires_at=180)
        result = self.engine.process_quote(order["order_id"],self.quote(),evaluated_at=102)
        self.assertEqual(result["status"],"FILLED")
        self.assertEqual(result["fill_quantity"],3)
        self.assertFalse(result["real_orders_sent"])

    def test_partial_fill_uses_available_depth_only(self):
        order = self.engine.create_order("BTC-15M","no",5,created_at=100,expires_at=180)
        result = self.engine.process_quote(order["order_id"],
            self.quote(no_ask_depth=2),evaluated_at=102)
        self.assertEqual(result["status"],"PARTIALLY_FILLED")
        self.assertEqual(result["filled_qty"],2)
        self.assertEqual(result["remaining_qty"],3)

    def test_zero_depth_rejected(self):
        order = self.engine.create_order("BTC-15M","yes",1,created_at=100,expires_at=180)
        result = self.engine.process_quote(order["order_id"],
            self.quote(yes_ask_depth=0),evaluated_at=102)
        self.assertEqual(result["status"],"REJECTED")

    def test_missing_quote_rejected(self):
        order = self.engine.create_order("BTC-15M","yes",1,created_at=100,expires_at=180)
        self.assertEqual(self.engine.process_quote(order["order_id"],None,102)["status"],"REJECTED")

    def test_stale_quote_rejected(self):
        order = self.engine.create_order("BTC-15M","yes",1,created_at=100,expires_at=180)
        result=self.engine.process_quote(order["order_id"],self.quote(captured_at=101),evaluated_at=120)
        self.assertEqual(result["status"],"REJECTED")

    def test_quote_after_signal_or_settlement_rejected(self):
        order = self.engine.create_order("BTC-15M","yes",1,created_at=100,expires_at=180)
        late=self.quote(captured_at=201,settlement_at=200)
        self.assertEqual(self.engine.process_quote(order["order_id"],late,202)["status"],"REJECTED")

    def test_wrong_ticker_rejected(self):
        order=self.engine.create_order("BTC-15M","yes",1,created_at=100,expires_at=180)
        self.assertEqual(self.engine.process_quote(order["order_id"],
            self.quote(ticker="OTHER"),evaluated_at=102)["status"],"REJECTED")

    def test_expiry(self):
        order=self.engine.create_order("BTC-15M","yes",1,created_at=100,expires_at=110)
        self.assertEqual(self.engine.expire(order["order_id"],110)["status"],"EXPIRED")

    def test_replaying_same_quote_is_idempotent(self):
        order=self.engine.create_order("BTC-15M","yes",3,created_at=100,expires_at=180)
        quote=self.quote(yes_ask_depth=1)
        first=self.engine.process_quote(order["order_id"],quote,evaluated_at=102)
        second=self.engine.process_quote(order["order_id"],quote,evaluated_at=103)
        self.assertEqual(first["fill_id"],second["fill_id"])
        self.assertTrue(second["idempotent_replay"])
        self.assertEqual(self.engine.status()["filled_contracts"],1)

    def test_winning_outcome_is_not_a_fill(self):
        order=self.engine.create_order("BTC-15M","yes",1,created_at=100,expires_at=180)
        self.assertEqual(self.engine.status()["filled_contracts"],0)
        self.assertEqual(order["status"],"PENDING")

    def test_fill_and_event_records_are_append_only(self):
        order=self.engine.create_order("BTC-15M","yes",1,created_at=100,expires_at=180)
        self.engine.process_quote(order["order_id"],self.quote(),evaluated_at=102)
        with self.engine._db() as db:
            with self.assertRaisesRegex(Exception,"append-only"):
                db.execute("DELETE FROM paper_fills")
            with self.assertRaisesRegex(Exception,"append-only"):
                db.execute("DELETE FROM paper_order_events")


if __name__ == "__main__":
    unittest.main()
