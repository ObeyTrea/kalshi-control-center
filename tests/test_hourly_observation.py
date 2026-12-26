import unittest

from hourly_observation import collect_hourly_observation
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


if __name__ == "__main__":
    unittest.main()
