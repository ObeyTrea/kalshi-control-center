import unittest

from kalshi_account_read import read_private_account


class PrivateAccountReadTests(unittest.TestCase):
    def test_reads_balance_positions_orders_and_fills_without_writes(self):
        calls = []

        def private_get(path):
            calls.append(path)
            if path == "/portfolio/balance":
                return {"balance": 600}
            if path.startswith("/portfolio/positions?"):
                return {"market_positions": [{"ticker": "KXBTC15M-A"}], "cursor": None}
            if path.startswith("/portfolio/orders?"):
                return {"orders": [{"order_id": "o1"}], "cursor": None}
            if path.startswith("/portfolio/fills?"):
                return {"fills": [{"order_id": "o1"}], "cursor": None}
            raise AssertionError(path)

        result = read_private_account(private_get)
        self.assertEqual(result["balance"]["balance"], 600)
        self.assertEqual(result["read_summary"]["positions_count"], 1)
        self.assertEqual(result["read_summary"]["orders_count"], 1)
        self.assertEqual(result["read_summary"]["fills_count"], 1)
        self.assertTrue(result["read_summary"]["read_only"])
        self.assertFalse(result["read_summary"]["orders_submitted"])
        self.assertFalse(result["read_summary"]["orders_cancelled"])
        self.assertEqual(len(calls), 4)
        self.assertTrue(all(path.startswith("/portfolio/") for path in calls))

    def test_paginates_and_reports_when_recent_history_is_truncated(self):
        calls = []

        def private_get(path):
            calls.append(path)
            if path == "/portfolio/balance":
                return {}
            if path.startswith("/portfolio/positions?"):
                return {"market_positions": [], "cursor": None}
            if path.startswith("/portfolio/orders?"):
                return {"orders": [{"order_id": "o1"}], "cursor": "orders-page-2"}
            if path.startswith("/portfolio/orders?") and "cursor=" in path:
                return {"orders": [{"order_id": "o2"}], "cursor": None}
            if path.startswith("/portfolio/fills?"):
                return {"fills": [], "cursor": None}
            raise AssertionError(path)

        result = read_private_account(private_get, page_size=1, max_pages=1)
        self.assertEqual(result["read_summary"]["orders_count"], 1)
        self.assertTrue(result["read_summary"]["orders_truncated"])
        self.assertEqual(result["read_summary"]["orders_next_cursor"], "orders-page-2")

    def test_reads_multiple_pages_when_enabled(self):
        order_calls = []

        def private_get(path):
            if path == "/portfolio/balance":
                return {}
            if path.startswith("/portfolio/positions?"):
                return {"market_positions": [], "cursor": None}
            if path.startswith("/portfolio/orders?"):
                order_calls.append(path)
                if len(order_calls) == 1:
                    return {"orders": [{"order_id": "o1"}], "cursor": "next"}
                return {"orders": [{"order_id": "o2"}], "cursor": None}
            if path.startswith("/portfolio/fills?"):
                return {"fills": [], "cursor": None}
            raise AssertionError(path)

        result = read_private_account(private_get, page_size=1, max_pages=3)
        self.assertEqual(result["read_summary"]["orders_count"], 2)
        self.assertFalse(result["read_summary"]["orders_truncated"])
        self.assertEqual(len(order_calls), 2)

    def test_repeated_cursor_fails_closed(self):
        def private_get(path):
            if path == "/portfolio/balance":
                return {}
            if path.startswith("/portfolio/positions?"):
                return {"market_positions": [], "cursor": None}
            if path.startswith("/portfolio/orders?"):
                return {"orders": [], "cursor": "same"}
            if path.startswith("/portfolio/fills?"):
                return {"fills": [], "cursor": None}
            raise AssertionError(path)

        with self.assertRaises(RuntimeError):
            read_private_account(private_get, page_size=1, max_pages=3)

    def test_accepts_wrapped_data_payloads(self):
        def private_get(path):
            if path == "/portfolio/balance":
                return {"data": {"balance": 123}}
            if path.startswith("/portfolio/positions?"):
                return {"data": {"market_positions": [], "cursor": None}}
            if path.startswith("/portfolio/orders?"):
                return {"data": {"orders": [{"order_id": "wrapped"}], "cursor": None}}
            if path.startswith("/portfolio/fills?"):
                return {"data": {"fills": [], "cursor": None}}
            raise AssertionError(path)

        result = read_private_account(private_get)
        self.assertEqual(result["balance"]["data"]["balance"], 123)
        self.assertEqual(result["orders"][0]["order_id"], "wrapped")
        self.assertEqual(result["read_summary"]["orders_count"], 1)


if __name__ == "__main__":
    unittest.main()
