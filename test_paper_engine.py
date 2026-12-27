import tempfile
import unittest
from paper_engine import PaperEngine, PaperOrder


class PaperEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(delete=False)
        self.engine = PaperEngine(self.tmp.name)

    def tearDown(self):
        import os
        os.unlink(self.tmp.name)

    def test_trade_cap(self):
        # The contract quantity remains capped at 50; use fee estimate to
        # exercise the $1,000 all-in ceiling without changing quantity rules.
        with self.assertRaisesRegex(ValueError, "1,000.00 cap"):
            self.engine.place(PaperOrder("T", "yes", 99, 50, 95051))

    def test_duplicate_position(self):
        self.engine.place(PaperOrder("T", "yes", 25, 2))
        with self.assertRaises(ValueError):
            self.engine.place(PaperOrder("T", "no", 20, 1))

    def test_settlement(self):
        self.engine.place(PaperOrder("T", "yes", 25, 2))
        result = self.engine.settle("T", "yes")
        self.assertEqual(result["pnl_cents"], 150)
        self.assertFalse(result["real_order_sent"])

    def test_prior_day_open_position_still_counts_as_risk(self):
        self.engine.place(PaperOrder("OLD", "yes", 40, 1))
        with self.engine._db() as db:
            db.execute("UPDATE trades SET created_at=0 WHERE ticker='OLD'")
        status = self.engine.status()
        self.assertEqual(status["daily_open_risk_cents"], 40)
        self.assertEqual(status["daily_worst_case_pnl_cents"], -40)

    def test_real_orders_never_enabled(self):
        self.assertFalse(self.engine.status()["real_trading_enabled"])


if __name__ == "__main__":
    unittest.main()
