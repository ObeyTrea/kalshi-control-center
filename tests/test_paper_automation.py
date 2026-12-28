import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from paper_engine import PaperEngine, PaperOrder
import paper_automation


class FakeLifecycle:
    def __init__(self, engine):
        self.engine = engine
        self.order = None

    def create_order(self, **kwargs):
        self.order = kwargs
        return {"order_id": "fake-order", "status": "PENDING"}

    def process_quote(self, order_id, quote):
        side = self.order["side"]
        price = quote.yes_ask_cents if side == "yes" else quote.no_ask_cents
        depth = quote.yes_ask_depth if side == "yes" else quote.no_ask_depth
        if not depth:
            return {"order_id": order_id, "status": "REJECTED", "filled_qty": 0}
        qty = min(self.order["quantity"], depth)
        row = self.engine.place(PaperOrder(
            ticker=self.order["ticker"], side=side, price_cents=price,
            quantity=qty, fee_cents=self.order["fee_cents"] * qty,
            slippage_cents=self.order["slippage_cents"] * qty))
        return {"order_id": order_id, "status": "FILLED",
                "filled_qty": qty, "fill_quantity": qty,
                "price_cents": price, "all_in_cost_cents": row["cost_cents"]}


class PaperAutomationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = PaperEngine(str(Path(self.tmp.name) / "paper.sqlite3"), database_url="")
        self.lifecycle_patch = patch.object(
            paper_automation, "PaperFillLifecycle",
            side_effect=lambda **kwargs: FakeLifecycle(self.engine))
        self.lifecycle_patch.start()

    def tearDown(self):
        self.lifecycle_patch.stop()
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
            "yes_ask_depth": 5,
            "no_ask_depth": 5,
            "quote_snapshot_source": "KALSHI_PUBLIC_ORDERBOOK",
            "quote_snapshot_observed_at_utc": "2026-12-26T09:59:59+00:00",
            "quote_observed_at_utc": "2026-12-26T09:59:59+00:00",
            "generated_at_utc": "2026-12-26T10:00:00+00:00",
            "close_time_utc": "2026-12-26T10:05:00+00:00",
        }
        row.update(overrides)
        return row

    def test_strong_edge_creates_one_fee_aware_paper_trade(self):
        result = paper_automation.paper_trade_qualifying_prediction(self.prediction(), self.engine)
        self.assertEqual(result["status"], "PAPER_FILLED")
        self.assertEqual(result["all_in_cost_cents"], 43)
        self.assertFalse(result["real_order_sent"])
        self.assertEqual(self.engine.status()["paper_trades"], 1)

    def test_edge_tiers_overlap_and_create_only_one_paper_trade_per_market(self):
        cases = ((0.052, [0.05]), (0.058, [0.05, 0.055]),
                 (0.064, [0.05, 0.055, 0.06]),
                 (0.07, [0.05, 0.055, 0.06, 0.07]))
        for index, (edge, expected_tiers) in enumerate(cases, start=1):
            ticker = f"KXBTC15M-TEST-{index}"
            result = paper_automation.paper_trade_qualifying_prediction(
                self.prediction(market_ticker=ticker, model_minus_market=edge), self.engine)
            self.assertEqual(result["status"], "PAPER_FILLED")
            self.assertEqual(result["qualifying_edge_tiers"], expected_tiers)
            self.assertEqual(result["signal_strength_score"], round(abs(edge) * 999))
            self.assertEqual(self.engine.status()["paper_trades"], index)
            self.engine.settle(ticker, "yes")

    def test_no_side_uses_absolute_directional_edge_for_tiers(self):
        result = paper_automation.paper_trade_qualifying_prediction(
            self.prediction(candidate_side="no", model_minus_market=-0.058), self.engine)
        self.assertEqual(result["status"], "PAPER_FILLED")
        self.assertEqual(result["qualifying_edge_tiers"], [0.05, 0.055])
        self.assertEqual(result["signal_strength_score"], 58)
        self.assertIn("not a percentage", result["signal_strength_scale"])

    def test_missing_executable_depth_never_records_a_fill(self):
        result = paper_automation.paper_trade_qualifying_prediction(
            self.prediction(yes_ask_depth=None), self.engine)
        self.assertEqual(result["status"], "PAPER_SKIPPED_MISSING_EXECUTABLE_DEPTH")
        self.assertEqual(self.engine.status()["paper_trades"], 0)

    def test_zero_executable_depth_never_records_a_fill(self):
        result = paper_automation.paper_trade_qualifying_prediction(
            self.prediction(yes_ask_depth=0), self.engine)
        self.assertEqual(result["status"], "PAPER_SKIPPED_INSUFFICIENT_EXECUTABLE_DEPTH")
        self.assertEqual(self.engine.status()["paper_trades"], 0)

    def test_weak_edge_does_not_create_a_trade(self):
        result = paper_automation.paper_trade_qualifying_prediction(
            self.prediction(model_minus_market=0.04), self.engine)
        self.assertEqual(result["status"], "PAPER_SKIPPED_EDGE_BELOW_THRESHOLD")
        self.assertEqual(self.engine.status()["paper_trades"], 0)

    def test_higher_quote_is_accepted_under_new_one_thousand_dollar_cap(self):
        result = paper_automation.paper_trade_qualifying_prediction(
            self.prediction(yes_ask=0.99), self.engine)
        self.assertEqual(result["status"], "PAPER_FILLED")
        self.assertLessEqual(result["all_in_cost_cents"], 100000)
        self.assertEqual(self.engine.status()["paper_trades"], 1)

    def test_missing_or_late_quote_timestamp_is_never_qualified(self):
        for timestamp in (None, "2026-12-26T10:00:01+00:00",
                          "2026-12-26T10:05:00+00:00"):
            result = paper_automation.paper_trade_qualifying_prediction(
                self.prediction(quote_observed_at_utc=timestamp), self.engine)
            self.assertEqual(result["status"], "PAPER_SKIPPED_INVALID_QUOTE_TIMESTAMP")
            self.assertEqual(self.engine.status()["paper_trades"], 0)

    def test_prediction_at_or_after_settlement_is_never_qualified(self):
        for timestamp in ("2026-12-26T10:05:00+00:00",
                          "2026-12-26T10:06:00+00:00", None):
            result = paper_automation.paper_trade_qualifying_prediction(
                self.prediction(generated_at_utc=timestamp), self.engine)
            self.assertEqual(result["status"], "PAPER_SKIPPED_NON_PRE_SETTLEMENT_TIMESTAMP")
        self.assertEqual(self.engine.status()["paper_trades"], 0)


if __name__ == "__main__":
    unittest.main()
