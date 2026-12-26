import json
import unittest
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, NoEncryption

from kalshi_demo import KalshiDemoClient


class DemoOrderPayloadTests(unittest.TestCase):
    def _client(self, opener):
        private_key = Ed25519PrivateKey.generate()
        pem = private_key.private_bytes(
            Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()
        ).decode()
        return KalshiDemoClient(
            environ={
                "KALSHI_DEMO_API_KEY_ID": "demo-test-key",
                "KALSHI_DEMO_PRIVATE_KEY": pem,
            },
            opener=opener,
        )

    def test_no_order_uses_current_demo_api_payload_and_host(self):
        captured = {}

        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self):
                return json.dumps({"order": {"order_id": "demo-order-1"}}).encode()

        def opener(request, timeout):
            captured["url"] = request.full_url
            captured["method"] = request.method
            captured["body"] = json.loads(request.data.decode())
            return Response()

        client = self._client(opener)
        result = client.create_order(
            "KXBTC15M-TEST-00", "no", 4, count=1,
            client_order_id="BTC-SENTINEL-DEMO-PAYLOAD-TEST",
        )
        parsed = urlsplit(captured["url"])
        self.assertEqual(parsed.hostname, "external-api.demo.kalshi.co")
        self.assertEqual(parsed.path, "/trade-api/v2/portfolio/events/orders")
        self.assertEqual(captured["method"], "POST")
        self.assertEqual(captured["body"]["side"], "ask")
        self.assertEqual(captured["body"]["price"], "0.9600")
        self.assertEqual(captured["body"]["count"], "1.00")
        self.assertEqual(captured["body"]["time_in_force"], "immediate_or_cancel")
        self.assertEqual(captured["body"]["self_trade_prevention_type"], "taker_at_cross")
        self.assertNotIn("yes_price", captured["body"])
        self.assertEqual(result["order"]["order_id"], "demo-order-1")

    def test_yes_order_maps_to_bid_and_exact_dollar_price(self):
        captured = {}

        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self):
                return b'{"order":{"order_id":"demo-order-2"}}'

        def opener(request, timeout):
            captured["body"] = json.loads(request.data.decode())
            return Response()

        self._client(opener).create_order(
            "KXBTC15M-TEST-00", "yes", 45, count=1,
            client_order_id="BTC-SENTINEL-DEMO-YES-TEST",
        )
        self.assertEqual(captured["body"]["side"], "bid")
        self.assertEqual(captured["body"]["price"], "0.4500")

    def test_demo_probe_rejects_more_than_one_contract(self):
        client = self._client(lambda *_args, **_kwargs: self.fail("must not submit"))
        with self.assertRaises(ValueError):
            client.create_order(
                "KXBTC15M-TEST-00", "yes", 45, count=2,
                client_order_id="BTC-SENTINEL-DEMO-OVER-SIZE",
            )


if __name__ == "__main__":
    unittest.main()
