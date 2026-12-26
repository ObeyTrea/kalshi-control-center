import unittest
from unittest.mock import patch

from demo_auto import run_demo_prediction_order


class FakeLedger:
    def __init__(self, url):
        self.reserved = []
        self.outcomes = []

    def reserve(self, order_id, ticker, cents, cap):
        self.reserved.append((order_id, ticker, cents, cap))

    def mark_outcome(self, *args):
        self.outcomes.append(args)


class FakeClient:
    def __init__(self):
        self.calls = []

    def create_order(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return {"order": {"order_id": "demo-123", "status":"executed", "fill_count": "1.00", "remaining_count": "0.00"}}

    def get_order(self, order_id):
        return {"order":{"order_id":order_id,"status":"executed","fill_count":"1.00","remaining_count":"0.00"}}

    def get_market(self, ticker):
        return {"market":{"status":"active","result":""}}

    def list_orders(self, limit=100):
        return {"orders":[]}

    def cancel_order(self, order_id, ticker):
        return {"ok":True}


class FakeLifecycle:
    def __init__(self):
        self.records=[]
        self.updates=[]

    def record_intent(self, *args):
        self.records.append(args)

    def update(self, *args, **kwargs):
        self.updates.append((args,kwargs))



def prediction():
    return {
        "series_ticker": "KXBTC15M",
        "market_ticker": "KXBTC15M-TEST",
        "close_time_utc": "2026-12-26T03:15:00+00:00",
        "seconds_left": 300,
        "model_yes_probability": 0.80,
        "settlement_data_source": "CF_BRTI",
        "strategy_validation_status": "PASS",
        "strategy_validation_holdout_markets": 500,
        "yes_bid": 0.40,
        "yes_ask": 0.42,
        "no_ask": 0.60,
    }


class DemoAutoTests(unittest.TestCase):
    def setUp(self):
        self.env = {
            "DEMO_AUTO_TRADING_ENABLED": "1",
            "LIVE_TRADING_ENABLED": "0",
            "LIVE_RISK_DB": "postgresql://user:pass@db.example/test",
        }
        self.client = FakeClient()

    def test_submits_only_demo_order_after_durable_reservation(self):
        ledger = FakeLedger
        validation = {
            "status": "PASS",
            "validation_gates": {
                "at_least_500_out_of_sample_markets": True,
                "at_least_100_qualifying_holdout_trades": True,
                "positive_fee_and_slippage_adjusted_pnl": True,
                "model_brier_beats_market_midpoint_baseline": True,
            },
        }
        with patch("btc_validation.validation_status", return_value=validation):
            with patch("demo_auto.DailyRiskLedger", ledger):
                result = run_demo_prediction_order(self.env, prediction, self.client, FakeLifecycle())
        self.assertEqual(result["status"], "submitted_demo")
        self.assertEqual(result["environment"], "demo")
        self.assertFalse(result["real_orders_sent"])
        self.assertEqual(self.client.calls[0][0], ("KXBTC15M-TEST", "yes", 42, 1))
        self.assertLessEqual(result["reserved_risk_cents"], 50)
        self.assertEqual(result["estimated_fee_cents"], 2)
        self.assertEqual(result["estimated_slippage_cents"], 1)

    def test_disabled_by_default(self):
        env = dict(self.env)
        env["DEMO_AUTO_TRADING_ENABLED"] = "0"
        client = FakeClient()
        result = run_demo_prediction_order(env, prediction, client)
        self.assertEqual(result["status"], "disabled")
        self.assertEqual(client.calls, [])

    def test_production_live_switch_blocks_demo_workflow(self):
        env = dict(self.env)
        env["LIVE_TRADING_ENABLED"] = "1"
        client = FakeClient()
        result = run_demo_prediction_order(env, prediction, client)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(client.calls, [])

    def test_missing_postgres_blocks_order(self):
        env = dict(self.env)
        env["LIVE_RISK_DB"] = ""
        client = FakeClient()
        result = run_demo_prediction_order(env, prediction, client)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(client.calls, [])


if __name__ == "__main__":
    unittest.main()
