import unittest
from unittest.mock import patch

import btc_official_settlements as importer


class FakeCursor:
    def __init__(self):
        self.statements = []
        self.rowcount = 0
        self.fetchone_count = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql, params=None):
        self.statements.append((sql, params))

    def fetchone(self):
        self.fetchone_count += 1
        return (0, 0) if self.fetchone_count == 1 else (0,)

    def fetchall(self):
        return []


class FakeConnection:
    def __init__(self):
        self.cur = FakeCursor()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def cursor(self):
        return self.cur


class OfficialSettlementImporterTests(unittest.TestCase):
    def test_collects_only_officially_settled_yes_no_rows_across_pages(self):
        connections = []

        def connect(_url):
            connection = FakeConnection()
            connections.append(connection)
            return connection

        pages = [
            {
                "markets": [
                    {
                        "ticker": "KXBTC15M-TEST-YES",
                        "event_ticker": "KXBTC15M-TEST",
                        "status": "determined",
                        "result": "yes",
                        "settlement_ts": "2026-12-01T00:15:00Z",
                    },
                    {
                        "ticker": "KXBTC15M-TEST-OPEN",
                        "status": "open",
                        "result": "",
                        "settlement_ts": None,
                    },
                ],
                "cursor": "page-two",
            },
            {
                "markets": [
                    {
                        "ticker": "KXBTC15M-TEST-NO",
                        "event_ticker": "KXBTC15M-TEST",
                        "status": "settled",
                        "result": "no",
                        "settlement_ts": "2026-12-01T00:30:00Z",
                    }
                ],
                "cursor": None,
            },
        ]

        with patch.object(importer, "_fetch_page", side_effect=pages) as fetch:
            result = importer._collect_endpoint(
                "/historical/markets", "postgres://test", connect
            )

        self.assertEqual(result, {"pages": 2, "upserted": 2, "skipped": 1})
        self.assertEqual(fetch.call_count, 2)
        for call in fetch.call_args_list:
            self.assertEqual(call.args[1]["series_ticker"], "KXBTC15M")
            self.assertNotIn("mve_filter", call.args[1])
        inserts = [
            statement
            for connection in connections
            for statement, _params in connection.cur.statements
            if "INSERT INTO btc_official_market_settlements" in statement
        ]
        self.assertEqual(len(inserts), 2)
        self.assertIn("ON CONFLICT (market_ticker) DO UPDATE", inserts[0])

    def test_backfills_only_matching_observations_with_official_labels(self):
        connections = []

        def connect(_url):
            connection = FakeConnection()
            connections.append(connection)
            return connection

        result = importer._backfill_observations("postgres://test", connect)
        self.assertEqual(result["updated_observations"], 0)
        self.assertEqual(result["validation"]["status"], "NOT_VALIDATED")
        statements = [
            sql
            for connection in connections
            for sql, _params in connection.cur.statements
        ]
        update = next(sql for sql in statements if "UPDATE btc_signal_observations" in sql)
        self.assertIn("observation.market_ticker = settlement.market_ticker", update)
        self.assertIn("KALSHI_OFFICIAL", update)

    def test_skips_historical_archive_after_500_and_still_backfills(self):
        from datetime import datetime, timezone

        class ImportCursor:
            def __init__(self):
                self.sql = ""

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def execute(self, sql, params=None):
                self.sql = sql

            def fetchone(self):
                if "pg_try_advisory_lock" in self.sql:
                    return (True,)
                if "SELECT COUNT(*) FROM btc_official_market_settlements" in self.sql:
                    return (35638,)
                if "COUNT(*), MIN(settlement_ts)" in self.sql:
                    stamp = datetime(2026, 12, 26, tzinfo=timezone.utc)
                    return (35638, stamp, stamp, 17695, 17943)
                return (True,)

        class ImportConnection:
            def __init__(self):
                self.cur = ImportCursor()

            def cursor(self):
                return self.cur

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def close(self):
                pass

        with patch.object(importer, "_collect_endpoint", return_value={
            "pages": 1, "upserted": 0, "skipped": 0
        }) as collect, patch.object(importer, "_backfill_observations", return_value={
            "updated_observations": 4,
            "validation": {"status": "NOT_VALIDATED"}
        }) as backfill:
            result = importer.import_official_settlements(
                database_url="postgres://test", connect=lambda _url: ImportConnection()
            )

        collect.assert_called_once()
        self.assertEqual(collect.call_args.args[0], "/markets")
        backfill.assert_called_once()
        self.assertEqual(result["official_settlements"], 35638)
        self.assertEqual(result["observation_backfill"]["updated_observations"], 4)
        self.assertEqual(result["historical_endpoint"]["status"],
                         "SKIPPED_ARCHIVE_ALREADY_POPULATED")

    def test_repeated_pagination_cursor_fails_closed(self):
        def connect(_url):
            return FakeConnection()

        page = {"markets": [], "cursor": "same-cursor"}
        with patch.object(importer, "_fetch_page", return_value=page):
            with self.assertRaisesRegex(RuntimeError, "repeated pagination cursor"):
                importer._collect_endpoint(
                    "/markets", "postgres://test", connect
                )

    def test_paper_lifecycle_settlement_runs_after_successful_official_import(self):
        calls = []
        result = importer._settle_paper_trades_after_import(
            {"status": "IMPORTED"},
            settle=lambda: calls.append("settled") or {
                "status": "PAPER_SETTLEMENTS_PROCESSED",
                "settled": 1,
                "real_order_sent": False,
            },
        )
        self.assertEqual(calls, ["settled"])
        self.assertEqual(result["settled"], 1)
        self.assertFalse(result["real_order_sent"])

    def test_paper_lifecycle_settlement_is_skipped_without_official_import(self):
        calls = []
        result = importer._settle_paper_trades_after_import(
            {"status": "ALREADY_RUNNING"},
            settle=lambda: calls.append("settled"),
        )
        self.assertEqual(calls, [])
        self.assertEqual(result["status"], "SKIPPED_NO_OFFICIAL_IMPORT")
        self.assertFalse(result["real_order_sent"])
    def test_database_missing_does_not_start_or_enable_import(self):
        with patch.object(importer, "_db_url", return_value=None):
            result = importer.import_official_settlements(connect=lambda _url: None)
        self.assertEqual(result["status"], "DATABASE_UNAVAILABLE")
        self.assertFalse(result["execution_allowed"])


if __name__ == "__main__":
    unittest.main()
