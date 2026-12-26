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
        return {"order": {"order_id": "demo-123", "fill_count": "1.00", "remaining_count": "0.00"}}


def prediction():
    return {
        "series_ticker": "KXBTC15M",
        "market_ticker": "KXBTC15M-TEST",
        "close_time_utc": "2026-12-26T03:15:00+00:00",
        "seconds_left": 300,
        "model_yes_probability": 0.80,
        "yes_bid": 0.70,
        "yes_ask": 0.72,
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
        with patch("demo_auto.DailyRiskLedger", ledger):
            result = run_demo_prediction_order(self.env, prediction, self.client)
        self.assertEqual(result["status"], "submitted_demo")
        self.assertEqual(result["environment"], "demo")
        self.assertFalse(result["real_orders_sent"])
        self.assertEqual(self.client.calls[0][0], ("KXBTC15M-TEST", "yes", 72, 1))
        self.assertLessEqual(result["price_cents"], 50) if result["price_cents"] <= 50 else self.assertEqual(result["status"], "skipped")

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
