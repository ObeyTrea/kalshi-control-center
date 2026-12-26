import json
from io import BytesIO
from urllib.error import HTTPError
import unittest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization
from kalshi_demo import KalshiDemoClient, DEMO_TRADE_BASE, DEMO_READ_BASE


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def read(self): return self.payload


class DemoOrderTests(unittest.TestCase):
    def setUp(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
        self.requests = []
        def opener(req, timeout=15):
            self.requests.append(req)
            return FakeResponse({"order": {"order_id": "demo-123"}})
        self.client = KalshiDemoClient({
            "KALSHI_DEMO_API_KEY_ID": "demo-key",
            "KALSHI_DEMO_PRIVATE_KEY": pem,
            # Deliberately present Production values: Demo client must ignore them.
            "KALSHI_API_KEY_ID": "production-key",
            "KALSHI_PRIVATE_KEY": "not-a-key",
        }, opener=opener)

    def test_yes_order_uses_demo_v2_and_ioc(self):
        self.client.create_order("TICKER", "yes", 23)
        req = self.requests[-1]
        body = json.loads(req.data)
        self.assertEqual(req.method, "POST")
        self.assertEqual(req.full_url, DEMO_TRADE_BASE + "/portfolio/events/orders")
        self.assertEqual(body["side"], "bid")
        self.assertEqual(body["price"], "0.2300")
        self.assertEqual(body["time_in_force"], "immediate_or_cancel")
        self.assertEqual(body["count"], "1.00")
        self.assertTrue(req.get_header("Kalshi-access-key") == "demo-key")

    def test_no_order_converts_to_complementary_yes_ask(self):
        self.client.create_order("TICKER", "no", 23)
        body = json.loads(self.requests[-1].data)
        self.assertEqual(body["side"], "ask")
        self.assertEqual(body["price"], "0.7700")

    def test_list_and_cancel_use_demo_hosts_and_signed_methods(self):
        self.client.list_orders()
        self.assertTrue(self.requests[-1].full_url.startswith(DEMO_READ_BASE))
        self.assertEqual(self.requests[-1].method, "GET")
        self.client.get_order("abc-123")
        self.assertEqual(self.requests[-1].full_url, DEMO_READ_BASE + "/portfolio/orders/abc-123")
        self.assertEqual(self.requests[-1].method, "GET")
        self.client.cancel_order("abc-123", "KXBTC15M-TEST")
        self.assertEqual(self.requests[-1].full_url, DEMO_TRADE_BASE + "/portfolio/events/orders/abc-123?market_ticker=KXBTC15M-TEST")
        self.assertEqual(self.requests[-1].method, "DELETE")
        self.assertTrue(self.requests[-1].get_header("Kalshi-access-signature"))

    def test_rejects_more_than_one_contract_and_invalid_prices(self):
        with self.assertRaises(ValueError):
            self.client.create_order("TICKER", "yes", 23, count=2)
        with self.assertRaises(ValueError):
            self.client.create_order("TICKER", "yes", 0)

    def test_http_error_includes_safe_exchange_message(self):
        def opener(_request, timeout=15):
            error = HTTPError("https://demo.invalid", 409, "Conflict", {},
                               BytesIO(b'{"message":"Market is closed"}'))
            raise error
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
        client = KalshiDemoClient({
            "KALSHI_DEMO_API_KEY_ID": "demo-key",
            "KALSHI_DEMO_PRIVATE_KEY": pem,
        }, opener=opener)
        with self.assertRaisesRegex(RuntimeError, "Market is closed"):
            client.create_order("TICKER", "yes", 23)

    def test_demo_credentials_required_not_production_fallback(self):
        client = KalshiDemoClient({"KALSHI_API_KEY_ID":"prod", "KALSHI_PRIVATE_KEY":"prod"})
        with self.assertRaises(Exception):
            client.list_orders()


if __name__ == "__main__":
    unittest.main()
