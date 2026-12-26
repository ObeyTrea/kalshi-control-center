import unittest
from btc_validation import record_observation, validation_status


class FakeCursor:
    def __init__(self):
        self.calls = []
        self.result = (0, 0)
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def execute(self, query, params=None):
        self.calls.append((query, params))
    def fetchone(self):
        if len(self.calls) == 1:
            return self.result
        return (0,)


class FakeConnection:
    def __init__(self): self.cur = FakeCursor()
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def cursor(self): return self.cur


class BtcValidationTests(unittest.TestCase):
    def setUp(self):
        self.connection = FakeConnection()
    def connector(self, _url):
        return self.connection

    def test_observation_is_persisted_without_outcome_claim(self):
        prediction = {
            "market_ticker": "KXBTC15M-TEST",
            "generated_at_utc": "2026-12-25T20:00:00+00:00",
            "close_time_utc": "2026-12-25T20:15:00+00:00",
            "candidate_side": "yes",
            "yes_ask": 0.51, "no_ask": 0.50,
            "features": {"feature_asof_utc": "2026-12-25T20:00:00+00:00"},
        }
        self.assertTrue(record_observation(prediction, "postgresql://test", self.connector))
        sql = " ".join(call[0] for call in self.connection.cur.calls)
        self.assertIn("INSERT INTO btc_signal_observations", sql)
        self.assertNotIn("settlement_outcome", self.connection.cur.calls[1][0])

    def test_missing_database_fails_closed(self):
        self.assertFalse(record_observation({}, database_url=""))
        status = validation_status(database_url="")
        self.assertEqual(status["status"], "DATA_STORE_UNAVAILABLE")
        self.assertFalse(status["execution_allowed"])

    def test_validation_never_promotes_collector_to_trade_approval(self):
        status = validation_status("postgresql://test", self.connector)
        self.assertEqual(status["status"], "NOT_VALIDATED")
        self.assertIsNone(status["fee_and_slippage_adjusted_pnl"])
        self.assertFalse(status["execution_allowed"])

    def test_qualifying_trade_count_is_scoped_to_chronological_holdout(self):
        validation_status("postgresql://test", self.connector)
        trade_query = self.connection.cur.calls[2][0]
        self.assertIn("WITH market_labels AS", trade_query)
        self.assertIn("rn > market_count * 0.70", trade_query)
        self.assertIn("yes_ask > 0 AND yes_ask < 1", trade_query)
        self.assertIn("no_ask > 0 AND no_ask < 1", trade_query)
        self.assertIn("settlement_source = 'KALSHI_OFFICIAL'", trade_query)


if __name__ == "__main__":
    unittest.main()
