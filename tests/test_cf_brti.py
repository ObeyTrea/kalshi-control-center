import base64
import json
import unittest
from urllib.parse import urlparse, parse_qs

from cf_brti import BRTIDataError, CFBenchmarksBRTIClient, parse_values
from btc_prediction import brti_features


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def read(self):
        return json.dumps(self.payload).encode("utf-8")


class BRTIFeedTests(unittest.TestCase):
    def test_parse_official_cf_response_and_order_ticks(self):
        now = 1_800_000_000_000
        payload = {"payload": [
            {"value": "101.0", "time": now - 1000},
            {"value": "100.0", "time": now - 2000},
            {"value": "102.0", "time": now},
            {"value": "99.0", "time": now + 1000},
        ]}
        ticks = parse_values(payload, now_ms=now)
        self.assertEqual([x["value"] for x in ticks], [100.0, 101.0, 102.0])

    def test_reject_stale_feed(self):
        with self.assertRaises(BRTIDataError):
            parse_values({"payload": [{"value": "100", "time": 1000}]}, now_ms=20_000)

    def test_reject_empty_or_error_payload(self):
        for payload in ({"error": "not entitled", "payload": []}, {"payload": []}):
            with self.assertRaises(BRTIDataError):
                parse_values(payload, now_ms=10_000)

    def test_requires_written_permission_before_network(self):
        called = []
        client = CFBenchmarksBRTIClient(
            environ={"CF_BENCHMARKS_USERNAME": "u", "CF_BENCHMARKS_API_KEY": "k"},
            opener=lambda *a, **k: called.append(True),
            clock=lambda: 1_800_000_000_000,
        )
        with self.assertRaisesRegex(BRTIDataError, "written permission"):
            client.latest_values()
        self.assertEqual(called, [])

    def test_uses_official_basic_auth_endpoint(self):
        now = 1_800_000_000_000
        captured = {}
        def opener(request, timeout):
            captured["url"] = request.full_url
            captured["authorization"] = request.get_header("Authorization")
            captured["timeout"] = timeout
            return FakeResponse({"payload": [{"value": "100000", "time": now}]})
        client = CFBenchmarksBRTIClient(
            environ={
                "CF_BENCHMARKS_WRITTEN_PERMISSION_CONFIRMED": "true",
                "CF_BENCHMARKS_USERNAME": "demo-user",
                "CF_BENCHMARKS_API_KEY": "demo-key",
            },
            opener=opener,
            clock=lambda: now,
        )
        ticks = client.latest_values()
        self.assertEqual(ticks[-1]["value"], 100000.0)
        parsed = urlparse(captured["url"])
        self.assertEqual(parsed.netloc, "www.cfbenchmarks.com")
        self.assertEqual(parsed.path, "/api/v1/values")
        self.assertEqual(parse_qs(parsed.query)["id"], ["BRTI"])
        expected = "Basic " + base64.b64encode(b"demo-user:demo-key").decode("ascii")
        self.assertEqual(captured["authorization"], expected)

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
