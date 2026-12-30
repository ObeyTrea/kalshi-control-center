import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from kalshi_live import KalshiLiveOrderClient, DailyRiskLedger


class Response:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.payload


class V2OrderContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        private = ed25519.Ed25519PrivateKey.generate()
        pem = private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode()
        self.db = os.path.join(self.tmp.name, "risk.sqlite3")
        self.env = {
            "LIVE_TRADING_ENABLED": "1",
            "LIVE_EMERGENCY_STOP": "OFF",
            "KALSHI_ENV": "production",
            "LIVE_RISK_ACK": "I_ACCEPT_LIVE_RISK_LIMITS",
            "KALSHI_API_KEY_ID": "unit-test-key",
            "KALSHI_PRIVATE_KEY": pem,
            "LIVE_MAX_TRADE_CENTS": "100000",
            "LIVE_DAILY_RISK_CAP_CENTS": "10000",
            "LIVE_RISK_DB": "postgresql://unit:test@localhost/kalshi_test",
        }
        self.response = Response({
            "order_id": "mock-order",
            "client_order_id": "unit-test-order",
            "fill_count": "1.00",
            "remaining_count": "0.00",
            "ts_ms": 1,
        })
        self.opener = Mock(return_value=self.response)
        original_ledger = DailyRiskLedger
        db_path = self.db
        class TestLedger:
            def __init__(self, _url): self.inner = original_ledger(db_path)
            def reserve(self, *args): return self.inner.reserve(*args)
            def committed_today(self): return self.inner.committed_today()
        self.ledger_patch = patch("kalshi_live.DailyRiskLedger", TestLedger)
        self.ledger_patch.start()
        self.addCleanup(self.ledger_patch.stop)
        self.client = KalshiLiveOrderClient(environ=self.env, opener=self.opener)

    def tearDown(self):
        self.tmp.cleanup()

    def test_v2_order_path_and_payload(self):
        result = self.client.place_yes_bid(
            "KXBTC15M-TEST", 20, "1", client_order_id="unit-test-order"
        )
        self.assertTrue(result["accepted"])
        request = self.opener.call_args.args[0]
        self.assertEqual(request.full_url,
            "https://external-api.kalshi.com/trade-api/v2/portfolio/events/orders")
        body = json.loads(request.data)
        self.assertEqual(body, {
            "ticker": "KXBTC15M-TEST",
            "client_order_id": "unit-test-order",
            "side": "bid",
            "count": "1.00",
            "price": "0.2000",
            "time_in_force": "immediate_or_cancel",
            "self_trade_prevention_type": "taker_at_cross",
            "post_only": False,
            "cancel_order_on_pause": True,
            "reduce_only": False,
        })
        self.assertIn("Kalshi-access-signature", request.headers)
        self.assertIn("Kalshi-access-timestamp", request.headers)
        self.assertIn("Kalshi-access-key", request.headers)

    def test_duplicate_client_order_id_fails_closed_before_second_send(self):
        self.client.place_yes_bid("KXBTC15M-TEST", 20, "1",
                                  client_order_id="same-order")
        with self.assertRaises(Exception):
            self.client.place_yes_bid("KXBTC15M-TEST", 20, "1",
                                      client_order_id="same-order")
        self.assertEqual(self.opener.call_count, 1)


if __name__ == "__main__":
    unittest.main()
