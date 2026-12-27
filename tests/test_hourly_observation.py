import unittest

from datetime import datetime, timezone

from hourly_observation import (
    collect_hourly_observation,
    collect_reference_benchmark,
    seconds_since_latest_collection,
    seconds_until_next_collection,
)
from btc_prediction import PredictionDataError


class HourlyObservationTests(unittest.TestCase):
    def setUp(self):
        self.prediction = {
            "series_ticker": "KXBTC15M",
            "settlement_data_source": "CF_BRTI",
            "market_ticker": "KXBTC15M-TEST",
            "candidate_side": "yes",
            "generated_at_utc": "2026-12-26T10:00:00+00:00",
        }

    def test_quarter_hour_scheduler_targets_five_minutes_before_close(self):
        now = datetime(2026, 12, 26, 19, 7, 30, tzinfo=timezone.utc)
        self.assertEqual(seconds_until_next_collection(now), 150.0)
        now = datetime(2026, 12, 26, 19, 58, 0, tzinfo=timezone.utc)
        self.assertEqual(seconds_until_next_collection(now), 720.0)

    def test_startup_catchup_detects_recent_collection_slot(self):
        now = datetime(2026, 12, 26, 19, 11, 30, tzinfo=timezone.utc)
        self.assertEqual(seconds_since_latest_collection(now), 90.0)
        now = datetime(2026, 12, 26, 19, 13, 0, tzinfo=timezone.utc)
        self.assertEqual(seconds_since_latest_collection(now), 180.0)

    def test_records_official_observation_without_order_execution(self):
        persisted = []
        result = collect_hourly_observation(
            prediction_fn=lambda: self.prediction,
            record_fn=lambda prediction: persisted.append(prediction) or True,
        )
        self.assertEqual(result["status"], "OBSERVATION_RECORDED")
        self.assertEqual(len(persisted), 1)
        self.assertTrue(result["observation_persisted"])
        self.assertFalse(result["execution_allowed"])
        self.assertFalse(result["real_orders_sent"])

    def test_rejects_nonofficial_data_source(self):
        prediction = dict(self.prediction, settlement_data_source="COINBASE")
        result = collect_hourly_observation(
            prediction_fn=lambda: prediction,
            record_fn=lambda _prediction: self.fail("must not persist proxy data"),
        )
        self.assertEqual(result["status"], "SKIPPED_NONOFFICIAL_SOURCE")
        self.assertFalse(result["real_orders_sent"])

    def test_reports_failed_persistence(self):
        result = collect_hourly_observation(
            prediction_fn=lambda: self.prediction,
            record_fn=lambda _prediction: False,
        )
        self.assertEqual(result["status"], "OBSERVATION_NOT_PERSISTED")
        self.assertFalse(result["observation_persisted"])

    def test_prediction_error_fails_closed(self):
        def fail():
            raise PredictionDataError("CF-BRTI feed is stale; prediction skipped.")
        result = collect_hourly_observation(prediction_fn=fail)
        self.assertEqual(result["status"], "PREDICTION_UNAVAILABLE")
        self.assertIn("CF-BRTI feed is stale", result["reason"])
        self.assertFalse(result["execution_allowed"])

    def test_reference_benchmark_is_persisted_without_execution(self):
        snapshot = {
            "benchmark_id": "OPEN_BTC_USD_MEDIAN",
            "generated_at_utc": "2026-12-26T10:00:00+00:00",
            "quality_status": "PASS",
        }
        persisted = []
        result = collect_reference_benchmark(
            benchmark_fn=lambda: snapshot,
            record_fn=lambda item: persisted.append(item) or True,
        )
        self.assertEqual(result["status"], "BENCHMARK_RECORDED")
        self.assertEqual(persisted, [snapshot])
        self.assertTrue(result["observation_persisted"])
        self.assertFalse(result["execution_allowed"])
        self.assertFalse(result["real_orders_sent"])

    def test_reference_benchmark_failure_does_not_claim_persistence(self):
        result = collect_reference_benchmark(
            benchmark_fn=lambda: (_ for _ in ()).throw(RuntimeError("offline"))
        )
        self.assertEqual(result["status"], "BENCHMARK_UNAVAILABLE")
        self.assertFalse(result["execution_allowed"])


if __name__ == "__main__":
    unittest.main()
