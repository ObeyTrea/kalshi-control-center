import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from paper_engine import PaperEngine, PaperOrder


class PaperEngineSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = PaperEngine(str(Path(self.tmp.name) / "paper.sqlite3"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_one_trade_under_fifty_cents_is_recorded_as_paper_only(self):
        result = self.engine.place(PaperOrder("TICKER-A", "yes", 25, 2))
        self.assertEqual(result["cost_cents"], 50)
        self.assertFalse(result["real_order_sent"])
        self.assertEqual(self.engine.status()["open_positions"], 1)

    def test_trade_cost_cap_is_enforced_on_total_quantity(self):
        with self.assertRaisesRegex(ValueError, "50-cent"):
            self.engine.place(PaperOrder("TICKER-A", "yes", 26, 2))

    def test_duplicate_unsettled_ticker_is_blocked(self):
        self.engine.place(PaperOrder("TICKER-A", "yes", 20))
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.engine.place(PaperOrder("TICKER-A", "no", 20))

    def test_invalid_inputs_are_rejected(self):
        for order in (
            PaperOrder("", "yes", 10),
            PaperOrder("T", "maybe", 10),
            PaperOrder("T", "yes", 0),
            PaperOrder("T", "yes", 100),
            PaperOrder("T", "yes", 10, 0),
            PaperOrder("T", "yes", 10, True),
        ):
            with self.subTest(order=order), self.assertRaises(ValueError):
                self.engine.place(order)

    def test_daily_worst_case_loss_cap_blocks_additional_risk(self):
        self.engine.place(PaperOrder("TICKER-A", "yes", 50))
        self.engine.place(PaperOrder("TICKER-B", "yes", 50))
        self.engine.place(PaperOrder("TICKER-C", "yes", 50))
        self.engine.place(PaperOrder("TICKER-D", "yes", 50))
        with self.assertRaisesRegex(ValueError, "daily paper loss"):
            self.engine.place(PaperOrder("TICKER-E", "yes", 1))

    def test_settlement_win_loss_and_duplicate_settlement(self):
        self.engine.place(PaperOrder("TICKER-A", "yes", 30, 2))
        win = self.engine.settle("TICKER-A", "yes")
        self.assertEqual(win["pnl_cents"], 140)
        self.assertTrue(win["settled"])
        with self.assertRaisesRegex(ValueError, "No unsettled"):
            self.engine.settle("TICKER-A", "yes")
        self.engine.place(PaperOrder("TICKER-B", "no", 30, 2))
        loss = self.engine.settle("TICKER-B", "yes")
        self.assertEqual(loss["pnl_cents"], -60)

    def test_paper_history_persists_across_engine_instances(self):
        self.engine.place(PaperOrder("TICKER-A", "yes", 10))
        reopened = PaperEngine(self.engine.db_path)
        self.assertEqual(reopened.status()["paper_trades"], 1)
        self.assertFalse(reopened.status()["real_trading_enabled"])


if __name__ == "__main__":
    unittest.main()
