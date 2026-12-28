import unittest
from urllib.parse import urlsplit, parse_qs

from kalshi_account_history_sync import _discover_subaccounts, collect_authenticated_history


class SubaccountDiscoveryTests(unittest.TestCase):
    def test_inventory_deduplicates_subaccount_exchange_pairs(self):
        rows = _discover_subaccounts(lambda path: {
            "subaccount_balances": [
                {"subaccount_number": 0, "exchange_index": 0, "balance": "6.00", "updated_ts": 1},
                {"subaccount_number": 2, "exchange_index": 1, "balance": "0.00", "updated_ts": 2},
                {"subaccount_number": 2, "exchange_index": 1, "balance": "0.00", "updated_ts": 2},
            ]
        })
        self.assertEqual(
            [(row["subaccount_number"], row["exchange_index"]) for row in rows],
            [(0, 0), (2, 1)],
        )

    def test_collection_queries_each_inventory_subaccount_separately(self):
        calls = []

        def fake_get(path):
            calls.append(path)
            parsed = urlsplit(path)
            if parsed.path == "/historical/cutoff":
                return {"orders_updated_ts": 100, "trades_created_ts": 100}
            if parsed.path == "/portfolio/subaccounts/balances":
                return {"subaccount_balances": [
                    {"subaccount_number": 0, "exchange_index": 0, "balance": "6.00", "updated_ts": 10},
                    {"subaccount_number": 2, "exchange_index": 0, "balance": "0.00", "updated_ts": 11},
                ]}
            key = {
                "/portfolio/orders": "orders",
                "/historical/orders": "orders",
                "/portfolio/fills": "fills",
                "/historical/fills": "fills",
                "/portfolio/positions": "market_positions",
                "/historical/positions": "market_positions",
                "/portfolio/settlements": "settlements",
            }[parsed.path]
            return {key: [], "cursor": ""}

        snapshot = collect_authenticated_history(fake_get)
        self.assertEqual(snapshot["subaccount_numbers_queried"], [0, 2])
        self.assertEqual(snapshot["inventory_scope"],
                         "visible_to_authenticated_api_key_may_be_restricted")
        self.assertTrue(snapshot["pagination_complete"])
        self.assertFalse(snapshot["coverage_complete"])
        queried_pairs = {
            (urlsplit(path).path, parse_qs(urlsplit(path).query).get("subaccount", [None])[0])
            for path in calls if "subaccount=" in path
        }
        expected_paths = {
            "/portfolio/orders", "/historical/orders",
            "/portfolio/fills", "/historical/fills",
            "/portfolio/positions", "/historical/positions",
            "/portfolio/settlements",
        }
        for subaccount in ("0", "2"):
            self.assertEqual(
                {path for path, account in queried_pairs if account == subaccount},
                expected_paths,
            )

    def test_empty_inventory_is_not_treated_as_complete(self):
        with self.assertRaises(RuntimeError):
            _discover_subaccounts(lambda path: {"subaccount_balances": []})


if __name__ == "__main__":
    unittest.main()
