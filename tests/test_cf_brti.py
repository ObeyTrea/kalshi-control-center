import json
import unittest
import io
from email.message import Message
from urllib.error import HTTPError
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, NoEncryption
from cf_brti import BRTIDataError, KalshiBRTIClient, parse_values
from btc_prediction import brti_features


class BRTIFeedTests(unittest.TestCase):

    def test_client_uses_correct_single_trade_api_path(self):
        now = 1_800_000_000_000
        private_key = Ed25519PrivateKey.generate()
        pem = private_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8,
                                        NoEncryption()).decode()
        captured = {}

        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self):
                return json.dumps({"data": {"payload": [
                    {"value": "100000", "time": now}
                ]}}).encode()

        def opener(request, timeout):
            captured["url"] = request.full_url
            return Response()

        client = KalshiBRTIClient(
            environ={"KALSHI_API_KEY_ID": "test-key-id",
                     "KALSHI_PRIVATE_KEY": pem},
            opener=opener,
            clock=lambda: now,
        )
        ticks = client.latest_values()
        parsed = urlsplit(captured["url"])
        self.assertEqual(parsed.path, "/trade-api/v2/cfbenchmarks/values")
        self.assertEqual(parse_qs(parsed.query),
                         {"id": ["BRTI"], "maxResolution": ["PER_SECOND"]})
        self.assertEqual(ticks[-1]["value"], 100000.0)


    def test_retries_rate_limited_request_with_backoff(self):
        now = 1_800_000_000_000
        private_key = Ed25519PrivateKey.generate()
        pem = private_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8,
                                        NoEncryption()).decode()
        calls = {"count": 0}

        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self):
                return json.dumps({"data": {"payload": [
                    {"value": "100000", "time": now}
                ]}}).encode()

        def opener(request, timeout):
            calls["count"] += 1
            if calls["count"] == 1:
                headers = Message()
                headers["Retry-After"] = "1"
                raise HTTPError(request.full_url, 429, "Too Many Requests", headers, io.BytesIO())
            return Response()

        client = KalshiBRTIClient(
            environ={"KALSHI_API_KEY_ID": "test-key-id", "KALSHI_PRIVATE_KEY": pem},
            opener=opener, clock=lambda: now,
        )
        with patch("cf_brti.time.sleep") as sleep:
            ticks = client.latest_values()
        self.assertEqual(calls["count"], 2)
        sleep.assert_called_once_with(1.0)
        self.assertEqual(ticks[-1]["value"], 100000.0)

    def test_does_not_retry_when_retry_after_exceeds_safe_window(self):
        now = 1_800_000_000_000
        private_key = Ed25519PrivateKey.generate()
        pem = private_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8,
                                        NoEncryption()).decode()
        calls = {"count": 0}

        def opener(request, timeout):
            calls["count"] += 1
            headers = Message()
            headers["Retry-After"] = "120"
            raise HTTPError(request.full_url, 429, "Too Many Requests", headers, io.BytesIO())

        client = KalshiBRTIClient(
            environ={"KALSHI_API_KEY_ID": "test-key-id", "KALSHI_PRIVATE_KEY": pem},
            opener=opener, clock=lambda: now,
        )
        with self.assertRaisesRegex(BRTIDataError, "30-second safety window"):
            client.latest_values()
        self.assertEqual(calls["count"], 1)

    def test_parse_authenticated_passthrough_envelope_and_order_ticks(self):
        now = 1_800_000_000_000
        payload = {"data": {"payload": [
            {"value": "101.0", "time": now - 1000},
            {"value": "100.0", "time": now - 2000},
            {"value": "102.0", "time": now},
            {"value": "99.0", "time": now + 1000},
        ]}}
        ticks = parse_values(payload, now_ms=now)
        self.assertEqual([x["value"] for x in ticks], [100.0, 101.0, 102.0])

    def test_reject_stale_feed(self):
        with self.assertRaises(BRTIDataError):
            parse_values({"data": {"payload": [{"value": "100", "time": 1000}]}},
                         now_ms=20_000)

    def test_reject_empty_or_error_payload(self):
        with self.assertRaises(BRTIDataError):
            parse_values({"data": {"error": "not entitled", "payload": []}}, now_ms=10_000)

    def test_builds_features_from_timestamped_brtI_ticks(self):
        now = 1_800_000_000_000
        ticks = [{"value": 100_000 + i * 0.2, "time_ms": now - (300-i)*1000}
                 for i in range(301)]
        features = brti_features(ticks, 100_000)
        self.assertGreater(features["ret_1m"], 0)
        self.assertGreater(features["ret_3m"], 0)
        self.assertGreater(features["ret_5m"], 0)
        self.assertGreater(features["vol_5m"], 0)
        self.assertEqual(features["spot"], ticks[-1]["value"])

    def test_rejects_insufficient_history(self):
        with self.assertRaises(Exception):
            brti_features([{"value": 100.0, "time_ms": 1}], 100.0)


if __name__ == "__main__":
    unittest.main()
