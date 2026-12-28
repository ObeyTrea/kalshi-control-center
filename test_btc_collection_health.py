import unittest
from datetime import datetime, timedelta, timezone

from scripts.check_btc_collection_health import evaluate_storage_status


class CollectionHealthTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
        self.payload = {
            "status": "CONNECTED",
            "execution_allowed": False,
            "signal_rows": 100,
            "benchmark_rows": 100,
            "latest_signal_at_utc": (self.now - timedelta(minutes=15)).isoformat(),
            "latest_benchmark_at_utc": (self.now - timedelta(minutes=15)).isoformat(),
        }

    def test_fresh_persisted_rows_pass(self):
        result = evaluate_storage_status(self.payload, now=self.now)
        self.assertEqual(result["status"], "FRESH")
        self.assertFalse(result["execution_allowed"])
        self.assertFalse(result["real_orders_sent"])

    def test_stale_signal_fails(self):
        self.payload["latest_signal_at_utc"] = (
            self.now - timedelta(minutes=26)
        ).isoformat()
        with self.assertRaisesRegex(RuntimeError, "BTC signal observation is stale"):
            evaluate_storage_status(self.payload, now=self.now)

    def test_missing_benchmark_fails(self):
        self.payload["latest_benchmark_at_utc"] = None
        with self.assertRaisesRegex(RuntimeError, "No persisted reference benchmark"):
            evaluate_storage_status(self.payload, now=self.now)

    def test_disconnected_database_fails(self):
        self.payload["status"] = "STORAGE_DIAGNOSTIC_ERROR"
        with self.assertRaisesRegex(RuntimeError, "not CONNECTED"):
            evaluate_storage_status(self.payload, now=self.now)

    def test_future_timestamp_fails(self):
        self.payload["latest_signal_at_utc"] = (
            self.now + timedelta(minutes=3)
        ).isoformat()
        with self.assertRaisesRegex(RuntimeError, "unexpectedly in the future"):
            evaluate_storage_status(self.payload, now=self.now)


if __name__ == "__main__":
    unittest.main()
