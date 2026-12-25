import json
import unittest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

from kalshi_demo import KalshiDemoClient, DemoConfigError, demo_status, DEMO_READ_BASE


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def read(self): return self.payload


class KalshiDemoTests(unittest.TestCase):
    def setUp(self):
        key = Ed25519PrivateKey.generate()
        self.pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode()
        self.env = {"KALSHI_DEMO_API_KEY_ID": "demo-test-id",
                    "KALSHI_DEMO_PRIVATE_KEY": self.pem,
                    "KALSHI_API_KEY_ID": "production-id",
                    "KALSHI_PRIVATE_KEY": "production-secret"}

    def test_demo_never_uses_production_credentials_when_demo_missing(self):
        with self.assertRaises(DemoConfigError):
            KalshiDemoClient({"KALSHI_API_KEY_ID":"prod", "KALSHI_PRIVATE_KEY":"secret"})._credentials()

    def test_demo_market_request_uses_demo_read_host_without_auth(self):
        seen = {}
        def opener(req, timeout=0):
            seen["url"] = req.full_url
            seen["headers"] = dict(req.header_items())
            return FakeResponse({"markets":[{"ticker":"DEMO"}]})
        result = KalshiDemoClient(self.env, opener).public_markets()
        self.assertEqual(result[0]["ticker"], "DEMO")
        self.assertTrue(seen["url"].startswith(DEMO_READ_BASE + "/markets?"))
        self.assertNotIn("Kalshi-access-key", seen["headers"])

    def test_demo_private_read_signs_and_uses_demo_host(self):
        seen = {}
        def opener(req, timeout=0):
            seen["url"] = req.full_url
            seen["headers"] = dict(req.header_items())
            if req.full_url.endswith("/portfolio/balance"):
                return FakeResponse({"balance": 1234})
            return FakeResponse({"market_positions":[]})
        result = KalshiDemoClient(self.env, opener).account_snapshot()
        self.assertTrue(result["authenticated"])
        self.assertTrue(seen["url"].startswith(DEMO_READ_BASE))
        self.assertIn("Kalshi-access-signature", seen["headers"])
        self.assertEqual(result["positions"], [])

    def test_unconfigured_status_does_not_fall_back_to_production(self):
        result = demo_status({"KALSHI_API_KEY_ID":"prod", "KALSHI_PRIVATE_KEY":"secret"})
        self.assertFalse(result["configured"])
        self.assertFalse(result["authenticated"])


if __name__ == "__main__":
    unittest.main()
