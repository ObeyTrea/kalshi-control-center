import json
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from kalshi_live import KalshiLiveOrderClient, LiveTradingDisabled


class Response:
    def __init__(self, payload):
        self.payload = payload
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def read(self): return json.dumps(self.payload).encode()


class Ledger:
    calls = []
    def __init__(self, _url): pass
    def reserve(self, *args): self.calls.append(("reserve", args))
    def mark_outcome(self, *args, **kwargs): self.calls.append(("outcome", args, kwargs))


class KalshiV2ExecutionTests(unittest.TestCase):
    def setUp(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
        self.env = {
            "LIVE_TRADING_ENABLED": "1", "KALSHI_ENV": "production",
            "LIVE_RISK_ACK": "I_ACCEPT_LIVE_RISK_LIMITS", "LIVE_EMERGENCY_STOP": "OFF",
            "KALSHI_API_KEY_ID": "test-key", "KALSHI_PRIVATE_KEY": pem,
            "LIVE_MAX_TRADE_CENTS": "100000", "LIVE_DAILY_RISK_CAP_CENTS": "10000",
            "LIVE_RISK_DB": "postgresql://unit:test@localhost/kalshi_test",
        }
        Ledger.calls = []
        self.requests = []

    def client(self, payload=None):
        def opener(req, timeout=15):
            self.requests.append(req)
            return Response(payload or {"order_id":"order-12345678","fill_count":"0","remaining_count":"1.00"})
        return KalshiLiveOrderClient(self.env.copy(), opener=opener)

    def test_no_bid_uses_ask_and_yes_complement_price(self):
        with patch("kalshi_live.DailyRiskLedger", Ledger):
            result = self.client().place_no_bid("KXBTC15M-TEST", 20, "2.00", "no-test-1")
        body = json.loads(self.requests[0].data.decode())
        self.assertEqual(body["side"], "ask")
        self.assertEqual(body["price"], "0.8000")
        self.assertEqual(body["count"], "2.00")
        self.assertEqual(Ledger.calls[0][1][2], 46)
        self.assertEqual(result["outcome"], "no")

    def test_no_bid_enforces_cost_limit_before_network(self):
        with patch("kalshi_live.DailyRiskLedger", Ledger):
            with self.assertRaises(ValueError):
                self.client().place_no_bid("KXBTC15M-TEST", 99, "1000")
        self.assertEqual(self.requests, [])

    def test_cancel_and_get_order_use_v2_order_path(self):
        client = self.client({"order":{"order_id":"order-12345678"}})
        client.get_order("order-12345678")
        client.cancel_order("order-12345678", "KXBTC15M-TEST")
        self.assertEqual(self.requests[0].method, "GET")
        self.assertTrue(self.requests[0].full_url.startswith("https://external-api-read.kalshi.com/trade-api/v2/"))
        self.assertTrue(self.requests[0].full_url.endswith("/portfolio/orders/order-12345678"))
        self.assertEqual(self.requests[1].method, "DELETE")
        self.assertTrue(self.requests[1].full_url.startswith("https://external-api.kalshi.com/trade-api/v2/"))
        self.assertIn("market_ticker=KXBTC15M-TEST", self.requests[1].full_url)

    def test_cancel_stays_blocked_when_emergency_stop_is_active(self):
        self.env["LIVE_EMERGENCY_STOP"] = "ON"
        client = KalshiLiveOrderClient(self.env.copy(), opener=lambda *a, **k: self.fail("network called"))
        with self.assertRaises(LiveTradingDisabled):
            client.cancel_order("order-12345678", "KXBTC15M-TEST")


if __name__ == "__main__":
    unittest.main()
