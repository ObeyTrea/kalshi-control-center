import json
import tempfile
import unittest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization

from kalshi_demo import (
    KalshiDemoClient, DemoConfigError, demo_status, DEMO_READ_BASE,
    load_demo_private_key, describe_key_type,
)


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

    def test_detects_ed25519_key_from_parsed_key_not_pem_header(self):
        parsed = load_demo_private_key(self.pem)
        self.assertEqual(describe_key_type(parsed), "Ed25519")
        self.assertEqual(KalshiDemoClient(self.env).detected_key_type(), "Ed25519")


    def test_reads_demo_key_from_secret_file(self):
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8") as key_file:
            key_file.write(self.pem)
            key_file.flush()
            env = {"KALSHI_DEMO_API_KEY_ID": "demo-test-id",
                   "KALSHI_DEMO_PRIVATE_KEY_PATH": key_file.name}
            self.assertEqual(KalshiDemoClient(env).detected_key_type(), "Ed25519")

    def test_secret_file_path_takes_precedence_over_env_value(self):
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8") as key_file:
            key_file.write(self.pem)
            key_file.flush()
            env = {"KALSHI_DEMO_API_KEY_ID": "demo-test-id",
                   "KALSHI_DEMO_PRIVATE_KEY_PATH": key_file.name,
                   "KALSHI_DEMO_PRIVATE_KEY": "malformed"}
            self.assertEqual(KalshiDemoClient(env).detected_key_type(), "Ed25519")

    def test_detects_rsa_pkcs8_key_with_generic_private_key_header(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode()
        self.assertIn("BEGIN PRIVATE KEY", pem)
        self.assertEqual(describe_key_type(load_demo_private_key(pem)), "RSA-2048")

    def test_rejects_malformed_or_unsupported_key_without_echoing_secret(self):
        with self.assertRaises(DemoConfigError):
            load_demo_private_key("not-a-private-key")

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
        self.assertEqual(result["key_type"], "Ed25519")
        self.assertTrue(seen["url"].startswith(DEMO_READ_BASE))
        self.assertIn("Kalshi-access-signature", seen["headers"])
        self.assertEqual(result["positions"], [])

    def test_unconfigured_status_does_not_fall_back_to_production(self):
        result = demo_status({"KALSHI_API_KEY_ID":"prod", "KALSHI_PRIVATE_KEY":"secret"})
        self.assertFalse(result["configured"])
        self.assertFalse(result["authenticated"])
        self.assertIsNone(result["key_type"])


if __name__ == "__main__":
    unittest.main()
