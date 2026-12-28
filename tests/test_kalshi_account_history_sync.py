import unittest
import os
import uuid
from datetime import datetime, timezone
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from kalshi_account_history_sync import collect_authenticated_history, NeonAccountHistoryStore


class AccountHistoryPaginationTests(unittest.TestCase):
    def test_reads_live_and_historical_orders_fills_and_positions(self):
        calls = []
        def get(path):
            calls.append(path)
            parsed = urlsplit(path)
            params = parse_qs(parsed.query)
            if parsed.path == "/historical/cutoff":
                return {"orders_updated_ts": "2026-01-01T00:00:00Z"}
            if parsed.path == "/portfolio/subaccounts/balances":
                return {"subaccount_balances": [{"subaccount_number": 0, "exchange_index": 0, "balance": "6.0075", "updated_ts": 1798500000}]}
            if parsed.path.endswith("/orders"):
                key = "orders"
                row = {"order_id": "o1", "ticker": "KXBTC15M-A"}
            elif parsed.path.endswith("/fills"):
                key = "fills"
                row = {"fill_id": "f1", "order_id": "o1", "ticker": "KXBTC15M-A"}
            elif parsed.path.endswith("/positions"):
                key = "market_positions"
                row = {"ticker": "KXBTC15M-A", "position_fp": "1"}
            elif parsed.path.endswith("/settlements"):
                key = "settlements"
                row = {"ticker": "KXBTC15M-A", "market_result": "yes"}
            else:
                raise AssertionError(path)
            return {key: [row], "cursor": ""}
        with patch.dict("os.environ", {"KALSHI_ACCOUNT_SUBACCOUNT": "0"}):
            result = collect_authenticated_history(get)
        self.assertEqual(set(result["records"]), {"orders", "fills", "positions", "settlements"})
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
            if parsed.path == "/portfolio/subaccounts/balances":
                return {"subaccount_balances": [{"subaccount_number": 0, "exchange_index": 0, "balance": "0"}]}
            if parsed.path == "/portfolio/orders":
                cursor = params.get("cursor", [None])[0]
                if cursor is None:
                    return {"orders": [{"order_id": "same"}, {"order_id": "live"}], "cursor": "next"}
                return {"orders": [{"order_id": "last"}], "cursor": ""}
            if parsed.path == "/historical/orders":
                return {"orders": [{"order_id": "same"}, {"order_id": "archived"}], "cursor": ""}
            if parsed.path.endswith("/fills"):
                return {"fills": [], "cursor": ""}
            if parsed.path.endswith("/settlements"):
                return {"settlements": [], "cursor": ""}
            if parsed.path.endswith("/settlements"):
                return {"settlements": [], "cursor": ""}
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
            if parsed.path == "/portfolio/subaccounts/balances":
                return {"subaccount_balances": [{"subaccount_number": 0, "exchange_index": 0, "balance": "0"}]}
            if parsed.path == "/portfolio/orders":
                return {"orders": [], "cursor": "repeat"}
            if parsed.path.endswith("/orders"):
                return {"orders": [], "cursor": ""}
            if parsed.path.endswith("/fills"):
                return {"fills": [], "cursor": ""}
            if parsed.path.endswith("/settlements"):
                return {"settlements": [], "cursor": ""}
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
            if parsed.path == "/portfolio/subaccounts/balances":
                return {"subaccount_balances": [{"subaccount_number": 0, "exchange_index": 0, "balance": "0"}]}
            if parsed.path.endswith("/orders"):
                return {"orders": [], "cursor": ""}
            if parsed.path.endswith("/fills"):
                return {"fills": [], "cursor": ""}
            if parsed.path.endswith("/settlements"):
                return {"settlements": [], "cursor": ""}
            if parsed.path.endswith("/positions"):
                return {"market_positions": [], "cursor": ""}
            raise AssertionError(path)
        result = collect_authenticated_history(get)
        self.assertTrue(result["pagination_complete"])
        self.assertFalse(result["coverage_complete"])
        self.assertIn("cutoff_read_error", result["cutoff"])


    def test_discovers_and_queries_each_visible_subaccount(self):
        calls = []
        def get(path):
            calls.append(path)
            parsed = urlsplit(path)
            params = parse_qs(parsed.query)
            if parsed.path == "/historical/cutoff":
                return {}
            if parsed.path == "/portfolio/subaccounts/balances":
                return {"subaccount_balances": [
                    {"subaccount_number": 0, "exchange_index": 0, "balance": "6.00", "updated_ts": 100},
                    {"subaccount_number": 2, "exchange_index": 0, "balance": "0.00", "updated_ts": 101},
                ]}
            if parsed.path.endswith("/orders"):
                return {"orders": [{"order_id": "order-" + params["subaccount"][0]}], "cursor": ""}
            if parsed.path.endswith("/fills"):
                return {"fills": [{"fill_id": "fill-" + params["subaccount"][0]}], "cursor": ""}
            if parsed.path.endswith("/settlements"):
                return {"settlements": [{"ticker": "KXBTC15M-" + params["subaccount"][0], "market_result": "yes"}], "cursor": ""}
            if parsed.path.endswith("/positions"):
                return {"market_positions": [{"ticker": "KXBTC15M-A", "position_fp": "0"}], "cursor": ""}
            raise AssertionError(path)
        result = collect_authenticated_history(get)
        self.assertEqual(result["subaccount_numbers_queried"], [0, 2])
        self.assertEqual(result["inventory_scope"], "visible_to_authenticated_api_key_may_be_restricted")
        self.assertEqual(len(result["records"]["orders"]), 2)
        self.assertEqual(len(result["records"]["fills"]), 2)
        self.assertEqual(len(result["records"]["positions"]), 2)
        self.assertEqual(len(result["records"]["settlements"]), 2)
        self.assertTrue(any("subaccount=0" in path for path in calls))
        self.assertTrue(any("subaccount=2" in path for path in calls))
        self.assertFalse(result["coverage_complete"])
        self.assertFalse(result["execution_allowed"])

    def test_inventory_failure_fails_closed(self):
        def get(path):
            if urlsplit(path).path == "/historical/cutoff":
                return {}
            if urlsplit(path).path == "/portfolio/subaccounts/balances":
                raise RuntimeError("inventory unavailable")
            raise AssertionError(path)
        with self.assertRaises(RuntimeError):
            collect_authenticated_history(get)

class NeonAccountHistoryPersistenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.database_url = os.environ.get("TEST_DATABASE_URL")
        if not cls.database_url:
            raise unittest.SkipTest("TEST_DATABASE_URL is not configured")
        try:
            import psycopg
        except ImportError:
            raise unittest.SkipTest("psycopg is not installed")
        cls.psycopg = psycopg
        with psycopg.connect(cls.database_url) as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS orders (
                client_order_id TEXT, exchange_order_id TEXT, ticker TEXT,
                side TEXT, action TEXT, count INTEGER, limit_price_cents INTEGER,
                status TEXT, filled_count INTEGER, remaining_count INTEGER,
                reservation_id UUID, raw_response JSONB,
                created_at TIMESTAMPTZ, updated_at TIMESTAMPTZ)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS fills (
                fill_id TEXT, exchange_order_id TEXT, client_order_id TEXT,
                ticker TEXT, side TEXT, action TEXT, count INTEGER,
                price_cents INTEGER, fee_cents INTEGER, filled_at TIMESTAMPTZ,
                raw_response JSONB, created_at TIMESTAMPTZ)""")

    def test_persists_append_only_records_and_reports_ledger_gaps(self):
        store = NeonAccountHistoryStore(self.database_url)
        sync_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        item = {
            "identity_key": "order-actual-1",
            "record": {"order_id": "order-actual-1", "ticker": "KXBTC15M-TEST", "count": 1},
            "source_endpoints": ["/portfolio/orders", "/historical/orders"],
            "first_page": 1, "last_page": 1,
            "first_fetched_at_utc": now, "last_fetched_at_utc": now,
        }
        snapshot = {
            "sync_id": sync_id, "started_at_utc": now, "completed_at_utc": now,
            "coverage_complete": False, "pagination_complete": True,
            "account_scope": "subaccount:0", "subaccount": 0,
            "scope_note": "test scope", "cutoff": {"orders_updated_ts": now},
            "surfaces": {"orders_live": {"items": [], "pages_read": 1}},
            "records": {"orders": [item], "fills": [], "positions": []},
        }
        result = store.persist_and_reconcile(snapshot)
        self.assertEqual(result["saved"]["orders"], 1)
        self.assertTrue(result["pagination_complete"])
        self.assertFalse(result["coverage_complete"])
        self.assertEqual(result["reconciliation"]["status"], "UNMATCHED_RECORDS")
        self.assertEqual(result["reconciliation"]["account_orders_not_in_ledger"], ["order-actual-1"])
        with self.psycopg.connect(self.database_url) as conn:
            row = conn.execute(
                "SELECT identity_key, provenance_json->>'account_scope' FROM kalshi_account_history_records WHERE sync_id=%s",
                (uuid.UUID(sync_id),),
            ).fetchone()
        self.assertEqual(row, ("order-actual-1", "subaccount:0"))
        with self.assertRaises(self.psycopg.Error):
            with self.psycopg.connect(self.database_url) as conn:
                conn.execute(
                    "UPDATE kalshi_account_history_records SET identity_key='changed' WHERE sync_id=%s",
                    (uuid.UUID(sync_id),),
                )


if __name__ == "__main__":
    unittest.main()
