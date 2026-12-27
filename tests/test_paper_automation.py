import tempfile
import unittest
from pathlib import Path

from paper_engine import PaperEngine
from paper_automation import paper_trade_qualifying_prediction


class PaperAutomationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = PaperEngine(str(Path(self.tmp.name) / "paper.sqlite3"), database_url="")

    def tearDown(self):
        self.tmp.cleanup()

    def prediction(self, **overrides):
        row = {
            "series_ticker": "KXBTC15M",
            "settlement_data_source": "CF_BRTI",
            "status": "PREDICTION_AVAILABLE",
            "market_ticker": "KXBTC15M-TEST",
            "candidate_side": "yes",
            "model_minus_market": 0.08,
            "yes_ask": 0.40,
            "no_ask": 0.61,
            "quote_observed_at_utc": "2026-12-26T09:59:59+00:00",
            "generated_at_utc": "2026-12-26T10:00:00+00:00",
            "close_time_utc": "2026-12-26T10:05:00+00:00",
        }
        row.update(overrides)
        return row

    def test_strong_edge_creates_one_fee_aware_paper_trade(self):
        result = paper_trade_qualifying_prediction(self.prediction(), self.engine)
        self.assertEqual(result["status"], "PAPER_FILLED")
        self.assertEqual(result["all_in_cost_cents"], 43)
        self.assertFalse(result["real_order_sent"])
        self.assertEqual(self.engine.status()["paper_trades"], 1)

    def test_weak_edge_does_not_create_a_trade(self):
        result = paper_trade_qualifying_prediction(
            self.prediction(model_minus_market=0.04), self.engine
        )
        self.assertEqual(result["status"], "PAPER_SKIPPED_EDGE_BELOW_THRESHOLD")
        self.assertEqual(self.engine.status()["paper_trades"], 0)

    def test_expensive_quote_is_skipped_including_fee_and_slippage(self):
        result = paper_trade_qualifying_prediction(
            self.prediction(yes_ask=0.49), self.engine
        )
        self.assertEqual(result["status"], "PAPER_SKIPPED_ALL_IN_COST_CAP")
        self.assertGreater(result["all_in_cost_cents"], 50)
        self.assertEqual(self.engine.status()["paper_trades"], 0)

    def test_missing_or_late_quote_timestamp_is_never_qualified(self):
        invalid_quotes = (
            None,
            "2026-12-26T10:00:01+00:00",
            "2026-12-26T10:05:00+00:00",
        )
        for timestamp in invalid_quotes:
            with self.subTest(timestamp=timestamp):
                result = paper_trade_qualifying_prediction(
                    self.prediction(quote_observed_at_utc=timestamp), self.engine
                )
                self.assertEqual(result["status"], "PAPER_SKIPPED_INVALID_QUOTE_TIMESTAMP")
                self.assertEqual(self.engine.status()["paper_trades"], 0)

    def test_prediction_at_or_after_settlement_is_never_qualified(self):
        for timestamp in (
            "2026-12-26T10:05:00+00:00",
            "2026-12-26T10:06:00+00:00",
            None,
        ):
            result = paper_trade_qualifying_prediction(
                self.prediction(generated_at_utc=timestamp), self.engine
            )
            self.assertEqual(result["status"], "PAPER_SKIPPED_NON_PRE_SETTLEMENT_TIMESTAMP")
        self.assertEqual(self.engine.status()["paper_trades"], 0)


if __name__ == "__main__":
    unittest.main()
