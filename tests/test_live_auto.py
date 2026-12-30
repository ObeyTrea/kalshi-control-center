import unittest

from live_auto import choose_live_candidate, run_live_prediction_order


REQUIRED_GATES = {
    "at_least_500_out_of_sample_markets": True,
    "at_least_100_qualifying_holdout_trades": True,
    "positive_fee_and_slippage_adjusted_pnl": True,
    "model_brier_beats_market_midpoint_baseline": True,
}


def enabled_env():
    return {
        "LIVE_AUTO_TRADING_ENABLED": "1",
        "LIVE_TRADING_ENABLED": "1",
        "LIVE_EMERGENCY_STOP": "OFF",
        "KALSHI_ENV": "Production",
        "LIVE_MAX_TRADE_CENTS": "100000",
        "LIVE_DAILY_RISK_CAP_CENTS": "10000",
        "LIVE_RISK_ACK": "I_ACCEPT_LIVE_RISK_LIMITS",
    }


class LiveAutoTests(unittest.TestCase):
    def test_choose_no_with_fee_aware_edge_under_cap(self):
        quote = choose_live_candidate({
            "model_yes_probability": 0.30,
            "yes_ask": 0.60,
            "no_ask": 0.40,
        })
        self.assertEqual(quote["side"], "no")
        self.assertEqual(quote["all_in_cost_cents"], 43)
        self.assertGreaterEqual(quote["net_edge"], 0.07)

    def test_rejects_order_when_fee_and_slippage_push_cost_over_cap(self):
        self.assertIsNone(choose_live_candidate({
            "model_yes_probability": 0.95,
            "yes_ask": 0.48,
            "no_ask": 0.95,
        }, max_all_in_cents=50))

    def test_rejects_edge_below_seven_cents_net(self):
        self.assertIsNone(choose_live_candidate({
            "model_yes_probability": 0.50,
            "yes_ask": 0.45,
            "no_ask": 0.45,
        }))

    def test_rejects_missing_executable_ask(self):
        self.assertIsNone(choose_live_candidate({
            "model_yes_probability": 0.80,
            "yes_ask": None,
            "no_ask": 0.20,
        }))

    def test_controls_block_without_readiness_or_client_call(self):
        called = {"readiness": False, "client": False}
        def readiness():
            called["readiness"] = True
            return {"execution_allowed": True}
        def client_factory():
            called["client"] = True
            raise AssertionError("client must not be created")
        result = run_live_prediction_order(
            readiness, client_factory=client_factory, environ={"LIVE_AUTO_TRADING_ENABLED": "0"}
        )
        self.assertEqual(result["status"], "BLOCKED_CONTROLS")
        self.assertFalse(called["readiness"])
        self.assertFalse(called["client"])

    def test_readiness_blocks_before_prediction_or_order(self):
        called = {"prediction": False, "client": False}
        def prediction():
            called["prediction"] = True
            raise AssertionError("prediction should not run")
        def client_factory():
            called["client"] = True
            raise AssertionError("client should not be created")
        result = run_live_prediction_order(
            lambda: {"execution_allowed": False, "blockers": ["lifecycle not verified"]},
            client_factory=client_factory, prediction_fn=prediction,
            environ=enabled_env(),
        )
        self.assertEqual(result["status"], "BLOCKED_READINESS")
        self.assertFalse(called["prediction"])
        self.assertFalse(called["client"])

    def test_validation_requires_all_four_named_gates(self):
        readiness = {
            "execution_allowed": True,
            "strategy_validation": {"status": "PASS", "validation_gates": {}},
        }
        result = run_live_prediction_order(
            lambda: readiness, environ=enabled_env(),
            prediction_fn=lambda: self.fail("validation must block before prediction"),
        )
        self.assertEqual(result["status"], "BLOCKED_VALIDATION")

    def test_proxy_data_cannot_authorize_production_order(self):
        called = {"client": False}
        class FakeClient:
            def __init__(self): called["client"] = True
        prediction = {
            "status": "PREDICTION_AVAILABLE",
            "settlement_data_source": "COINBASE_PROXY",
            "market_ticker": "KXBTC15M-TEST-00",
            "model_yes_probability": 0.30,
            "yes_ask": 0.60,
            "no_ask": 0.40,
            "seconds_left": 300,
            "close_time_utc": "2026-12-26T12:15:00Z",
        }
        readiness = {
            "execution_allowed": True,
            "strategy_validation": {"status": "PASS", "validation_gates": REQUIRED_GATES},
        }
        result = run_live_prediction_order(
            lambda: readiness, client_factory=FakeClient,
            prediction_fn=lambda: prediction, record_fn=lambda _p: True,
            environ=enabled_env(),
        )
        self.assertEqual(result["status"], "BLOCKED_DATA_SOURCE")
        self.assertFalse(called["client"])

    def test_order_submission_uses_idempotent_no_order_path_only_after_all_gates(self):
        calls = {}
        class FakeClient:
            def place_yes_bid(self, **kwargs):
                calls["yes"] = kwargs
                raise AssertionError("wrong side")
            def place_no_bid(self, **kwargs):
                calls["no"] = kwargs
                return {"order_id": "fake-order", "accepted": True}

        prediction = {
            "status": "PREDICTION_AVAILABLE",
            "settlement_data_source": "CF_BRTI",
            "market_ticker": "KXBTC15M-TEST-00",
            "model_yes_probability": 0.30,
            "yes_ask": 0.60,
            "no_ask": 0.40,
            "seconds_left": 300,
            "close_time_utc": "2026-12-26T12:15:00Z",
        }
        readiness = {
            "execution_allowed": True,
            "strategy_validation": {"status": "PASS", "validation_gates": REQUIRED_GATES},
        }
        result = run_live_prediction_order(
            lambda: readiness, client_factory=FakeClient,
            prediction_fn=lambda: prediction, record_fn=lambda _p: True,
            environ=enabled_env(),
        )
        self.assertEqual(result["status"], "ORDER_ACCEPTED")
        self.assertEqual(result["side"], "no")
        self.assertEqual(calls["no"]["count"], 1)
        self.assertTrue(calls["no"]["client_order_id"].startswith("BTC-SENTINEL-LIVE-"))
        self.assertLessEqual(result["estimated_all_in_cents"], 100000)


if __name__ == "__main__":
    unittest.main()


class LiveRiskBudgetTests(unittest.TestCase):
    def test_declared_caps(self):
        from kalshi_live import MAX_ORDER_CENTS, MAX_DAILY_RISK_CENTS
        self.assertEqual(MAX_ORDER_CENTS, 100000)
        self.assertEqual(MAX_DAILY_RISK_CENTS, 10000)

    def test_sqlite_ledger_rejects_reservations_over_daily_budget(self):
        import os
        import tempfile
        from kalshi_live import DailyRiskLedger, RiskLimitError
        with tempfile.TemporaryDirectory() as folder:
            ledger = DailyRiskLedger(os.path.join(folder, "risk.sqlite"))
            ledger.reserve("order-one", "KXBTC15M-TEST-1", 10000, 10000)
            self.assertEqual(ledger.committed_today(), 10000)
            with self.assertRaises(RiskLimitError):
                ledger.reserve("order-two", "KXBTC15M-TEST-2", 1, 10000)
            self.assertEqual(ledger.committed_today(), 10000)
