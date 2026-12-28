import unittest
from datetime import datetime, timezone

from btc_connected_status import connected_pipeline_status


class FakeCursor:
    def __init__(self):
        self.queries = []
        self.current = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, query, params=None):
        self.queries.append(query.strip())
        if "FROM btc_signal_observations" in query and "ORDER BY generated_at_utc DESC" in query:
            self.current = (96, "KXBTC15M-TEST", datetime(2026, 12, 28, 5, 10, tzinfo=timezone.utc),
                            "yes", "725", "2026-12-28T05:10:01+00:00")
        elif "SUM(all_in_cost_cents)" in query:
            self.current = (3, 3, 37, datetime(2026, 12, 28, 1, 55, tzinfo=timezone.utc), 0)
        elif "LEFT JOIN LATERAL" in query:
            self.current = (3, 3)
        elif "FROM kalshi_account_history_sync_runs" in query:
            self.current = ("sync-id", datetime(2026, 12, 28, 5, 8, tzinfo=timezone.utc),
                            datetime(2026, 12, 28, 5, 9, tzinfo=timezone.utc),
                            False, True, "discovered_subaccounts:0", "coverage incomplete")
        elif "FROM kalshi_account_history_records" in query:
            self.current = [("fills", 28912, datetime(2026, 12, 28, 5, 9, tzinfo=timezone.utc))]
        else:
            self.current = None

    def fetchone(self):
        return self.current

    def fetchall(self):
        return self.current


class FakeConnection:
    def __init__(self):
        self.cursor_value = FakeCursor()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def cursor(self):
        return self.cursor_value


class ConnectedPipelineStatusTests(unittest.TestCase):
    def test_combines_shared_signal_paper_linkage_and_separate_account_sync(self):
        db = FakeConnection()
        result = connected_pipeline_status("postgresql://test", connect=lambda _: db)

        self.assertEqual(result["status"], "CONNECTED")
        self.assertEqual(result["shared_market_observation"]["observation_id"], 96)
        self.assertEqual(result["shared_market_observation"]["signal_strength_score"], 725)
        self.assertEqual(result["paper"]["orders_linked_to_source_observation"], 3)
        self.assertEqual(result["paper"]["orders_without_source_observation_match"], 0)
        self.assertFalse(result["actual_account"]["coverage_complete"])
        self.assertTrue(result["actual_account"]["pagination_complete"])
        self.assertTrue(result["books_remain_separate"])
        self.assertFalse(result["execution_allowed"])
        self.assertFalse(result["real_orders_sent"])
        self.assertTrue(all(q == "SET TRANSACTION READ ONLY" or q.startswith("SELECT")
                            for q in db.cursor_value.queries))

    def test_rejects_invalid_signal_score_without_reinterpreting_it(self):
        db = FakeConnection()
        original_execute = db.cursor_value.execute

        def execute(query, params=None):
            original_execute(query, params)
            if "ORDER BY generated_at_utc DESC" in query:
                row = list(db.cursor_value.current)
                row[4] = "1000"
                db.cursor_value.current = tuple(row)

        db.cursor_value.execute = execute
        result = connected_pipeline_status("postgresql://test", connect=lambda _: db)
        self.assertIsNone(result["shared_market_observation"]["signal_strength_score"])

    def test_missing_database_fails_closed(self):
        result = connected_pipeline_status(database_url="")
        self.assertEqual(result["status"], "DATABASE_UNAVAILABLE")
        self.assertFalse(result["connected"])
        self.assertFalse(result["execution_allowed"])
        self.assertFalse(result["real_orders_sent"])


if __name__ == "__main__":
    unittest.main()
