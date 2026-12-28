import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from kalshi_account_history_sync import collect_authenticated_history


class AccountHistoryPaginationTests(unittest.TestCase):
    def test_reads_live_and_historical_orders_fills_and_positions(self):
        calls = []
        def get(path):
            calls.append(path)
            parsed = urlsplit(path)
            params = parse_qs(parsed.query)
            if parsed.path == "/historical/cutoff":
                return {"orders_updated_ts": "2026-01-01T00:00:00Z"}
            if parsed.path.endswith("/orders"):
                key = "orders"
                row = {"order_id": "o1", "ticker": "KXBTC15M-A"}
            elif parsed.path.endswith("/fills"):
                key = "fills"
                row = {"fill_id": "f1", "order_id": "o1", "ticker": "KXBTC15M-A"}
            elif parsed.path.endswith("/positions"):
                key = "market_positions"
                row = {"ticker": "KXBTC15M-A", "position_fp": "1"}
            else:
                raise AssertionError(path)
            return {key: [row], "cursor": ""}
        with patch.dict("os.environ", {"KALSHI_ACCOUNT_SUBACCOUNT": "0"}):
            result = collect_authenticated_history(get)
        self.assertEqual(set(result["records"]), {"orders", "fills", "positions"})
        self.assertEqual(len(result["records"]["orders"]), 1)
        self.assertEqual(len(result["records"]["fills"]), 1)
        self.assertEqual(len(result["records"]["positions"]), 1)
        self.assertTrue(result["pagination_complete"])
        self.assertFalse(result["coverage_complete"])
        self.assertTrue(any("/historical/orders" in path for path in calls))
        self.assertTrue(any("/historical/fills" in path for path in calls))
        self.assertTrue(any("/historical/positions" in path for path in calls))
        self.assertTrue(any("settlement_status=all" in path for path in calls))

    def test_follows_cursor_and_deduplicates_live_archive_overlap(self):
        seen = {}
        def get(path):
            parsed = urlsplit(path)
            params = parse_qs(parsed.query)
            if parsed.path == "/historical/cutoff":
                return {"ok": True}
            if parsed.path == "/portfolio/orders":
                cursor = params.get("cursor", [None])[0]
                if cursor is None:
                    return {"orders": [{"order_id": "same"}, {"order_id": "live"}], "cursor": "next"}
                return {"orders": [{"order_id": "last"}], "cursor": ""}
            if parsed.path == "/historical/orders":
                return {"orders": [{"order_id": "same"}, {"order_id": "archived"}], "cursor": ""}
            if parsed.path.endswith("/fills"):
                return {"fills": [], "cursor": ""}
            if parsed.path.endswith("/positions"):
                return {"market_positions": [], "cursor": ""}
            raise AssertionError(path)
        result = collect_authenticated_history(get)
        orders = {row["identity_key"]: row for row in result["records"]["orders"]}
        self.assertEqual(set(orders), {"same", "live", "last", "archived"})
        self.assertEqual(orders["same"]["source_endpoints"], ["/portfolio/orders", "/historical/orders"])
        self.assertEqual(result["surfaces"]["orders_live"]["pages_read"], 2)
        self.assertEqual(result["surfaces"]["orders_live"]["duplicate_count"], 0)

    def test_repeated_cursor_fails_closed(self):
        def get(path):
            parsed = urlsplit(path)
            if parsed.path == "/historical/cutoff":
                return {}
            if parsed.path == "/portfolio/orders":
                return {"orders": [], "cursor": "repeat"}
            if parsed.path.endswith("/orders"):
                return {"orders": [], "cursor": ""}
            if parsed.path.endswith("/fills"):
                return {"fills": [], "cursor": ""}
            if parsed.path.endswith("/positions"):
                return {"market_positions": [], "cursor": ""}
            raise AssertionError(path)
        with self.assertRaises(RuntimeError):
            collect_authenticated_history(get)

    def test_marks_missing_cutoff_as_incomplete(self):
        def get(path):
            parsed = urlsplit(path)
            if parsed.path == "/historical/cutoff":
                raise OSError("not available")
            if parsed.path.endswith("/orders"):
                return {"orders": [], "cursor": ""}
            if parsed.path.endswith("/fills"):
                return {"fills": [], "cursor": ""}
            if parsed.path.endswith("/positions"):
                return {"market_positions": [], "cursor": ""}
            raise AssertionError(path)
        result = collect_authenticated_history(get)
        self.assertTrue(result["pagination_complete"])
        self.assertFalse(result["coverage_complete"])
        self.assertIn("cutoff_read_error", result["cutoff"])


if __name__ == "__main__":
    unittest.main()
