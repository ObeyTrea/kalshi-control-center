import unittest
from cf_brti import BRTIDataError, parse_values
from btc_prediction import brti_features


class BRTIFeedTests(unittest.TestCase):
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
        ticks = [{"value": 100_000 + i * 0.2, "time_ms": now - (299-i)*1000}
                 for i in range(300)]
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
