import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from paper_engine import PaperEngine, PaperOrder
import paper_automation
from btc_prediction import signal_strength_score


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
            "features": {"feature_asof_utc": "2026-12-26T09:59:58+00:00"},
            "quote_snapshot_observed_at_utc": "2026-12-26T09:59:59+00:00",
            "quote_observed_at_utc": "2026-12-26T09:59:59+00:00",
            "generated_at_utc": "2026-12-26T10:00:00+00:00",
            "close_time_utc": "2026-12-26T10:05:00+00:00",
        }
        row.update(overrides)
        if "signal_strength_score" not in overrides:
            row["signal_strength_score"] = signal_strength_score(row.get("model_minus_market"))
        return row

    def test_strong_edge_creates_one_fee_aware_paper_trade(self):
        result = paper_automation.paper_trade_qualifying_prediction(self.prediction(), self.engine)
        self.assertEqual(result["status"], "PAPER_FILLED")
        self.assertEqual(result["all_in_cost_cents"], 43)
        self.assertFalse(result["real_order_sent"])
        self.assertEqual(self.engine.status()["paper_trades"], 1)

    def test_percentage_edge_not_signal_score_is_the_paper_entry_gate(self):
        below = paper_automation.paper_trade_qualifying_prediction(
            self.prediction(market_ticker="KXBTC15M-TEST-BELOW", model_minus_market=0.0099),
            self.engine)
        self.assertEqual(below["status"], "PAPER_SKIPPED_EDGE_OUTSIDE_1_TO_999_PERCENT")
        self.assertEqual(self.engine.status()["paper_trades"], 0)

        cases = ((0.01, 10, 1.0), (0.058, 58, 5.8), (1.0, 999, 100.0))
        for index, (edge, score, edge_percent) in enumerate(cases, start=1):
            ticker = "KXBTC15M-TEST-%d" % index
            result = paper_automation.paper_trade_qualifying_prediction(
                self.prediction(market_ticker=ticker, model_minus_market=edge), self.engine)
            self.assertEqual(result["status"], "PAPER_FILLED")
            self.assertEqual(result["signal_strength_score"], score)
            self.assertAlmostEqual(result["edge_eligibility_percentage"], edge_percent)
            self.assertEqual(result["paper_entry_min_edge_eligibility_percentage"], 1.0)
            self.assertEqual(result["paper_entry_max_edge_eligibility_percentage"], 999.0)
            self.assertEqual(self.engine.status()["paper_trades"], index)
            self.engine.settle(ticker, "yes")

    def test_no_side_uses_directional_percentage_edge(self):
        result = paper_automation.paper_trade_qualifying_prediction(
            self.prediction(candidate_side="no", model_minus_market=-0.01), self.engine)
        self.assertEqual(result["status"], "PAPER_FILLED")
        self.assertEqual(result["signal_strength_score"], 10)
        self.assertEqual(result["edge_eligibility_percentage"], 1.0)
        self.assertIn("not a percentage", result["signal_strength_scale"])

    def test_invalid_or_zero_signal_score_does_not_create_a_trade(self):
        for score in (0, 1000, None, True):
            result = paper_automation.paper_trade_qualifying_prediction(
                self.prediction(signal_strength_score=score), self.engine)
            self.assertEqual(result["status"], "PAPER_SKIPPED_INVALID_SIGNAL_SCORE_OR_DIRECTION")
            self.assertEqual(self.engine.status()["paper_trades"], 0)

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

    def test_untrusted_orderbook_source_never_qualifies(self):
        result = paper_automation.paper_trade_qualifying_prediction(
            self.prediction(quote_snapshot_source="SYNTHETIC"), self.engine)
        self.assertEqual(result["status"], "PAPER_SKIPPED_UNTRUSTED_QUOTE_SOURCE")
        self.assertEqual(self.engine.status()["paper_trades"], 0)

    def test_feature_timestamp_must_precede_quotes(self):
        result = paper_automation.paper_trade_qualifying_prediction(
            self.prediction(feature_asof_utc="2026-12-26T10:00:00+00:00"), self.engine)
        self.assertEqual(result["status"], "PAPER_SKIPPED_INVALID_QUOTE_TIMESTAMP")
        self.assertEqual(self.engine.status()["paper_trades"], 0)

    def test_missing_nested_feature_timestamp_is_never_qualified(self):
        result = paper_automation.paper_trade_qualifying_prediction(
            self.prediction(features={"feature_asof_utc": None}), self.engine)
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
