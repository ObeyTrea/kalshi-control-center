import csv
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from offline_history_import import PreviewError, build_preview


class OfflineHistoryPreviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_csv_preview_preserves_rows_and_hashes(self):
        path = self.root / "history.csv"
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=["order_id", "created_time", "price"])
            writer.writeheader()
            writer.writerow({"order_id": "o-1", "created_time": "2026-01-01T00:00:00Z", "price": "0.42"})
        report = build_preview(path, source_domain="account_history")
        self.assertEqual(report["summary"]["records_read"], 1)
        self.assertEqual(report["records"][0]["record_identity"], "order_id:o-1")
        self.assertEqual(report["records"][0]["original_record"]["created_time"], "2026-01-01T00:00:00Z")
        self.assertEqual(len(report["source"]["sha256"]), 64)
        self.assertFalse(report["safety"]["kalshi_access"])
        self.assertFalse(report["safety"]["database_writes"])

    def test_json_and_jsonl_supported(self):
        json_path = self.root / "orders.json"
        json_path.write_text(json.dumps({"orders": [{"order_id": "a"}, {"order_id": "b"}]}))
        self.assertEqual(build_preview(json_path)["summary"]["records_read"], 2)
        jsonl_path = self.root / "fills.jsonl"
        jsonl_path.write_text('{"fill_id":"f1"}\n{"fill_id":"f2"}\n')
        self.assertEqual(build_preview(jsonl_path)["summary"]["records_read"], 2)

    def test_sqlite_is_read_only_and_tables_are_discovered(self):
        path = self.root / "paper.sqlite3"
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE trades (id INTEGER, ticker TEXT, created_at TEXT)")
            db.execute("INSERT INTO trades VALUES (1, 'BTC-1', '2026-01-01T00:00:00Z')")
        before = path.read_bytes()
        report = build_preview(path, source_domain="paper_ledger")
        self.assertEqual(report["container_details"]["tables"][0]["table"], "trades")
        self.assertEqual(report["summary"]["records_read"], 1)
        self.assertEqual(path.read_bytes(), before)

    def test_exact_duplicates_and_conflicting_identity_are_flagged(self):
        path = self.root / "duplicate.json"
        path.write_text(json.dumps([
            {"fill_id": "f1", "price": 20},
            {"fill_id": "f1", "price": 20},
            {"fill_id": "f1", "price": 21},
        ]))
        summary = build_preview(path)["summary"]
        self.assertEqual(summary["exact_duplicate_rows"], 1)
        self.assertEqual(summary["repeated_identity_groups"], 1)
        self.assertEqual(summary["identity_groups_with_conflicting_content"], 1)

    def test_rejects_missing_and_unsupported_inputs(self):
        with self.assertRaises(PreviewError):
            build_preview(self.root / "missing.csv")
        path = self.root / "history.xlsx"
        path.write_bytes(b"not supported")
        with self.assertRaises(PreviewError):
            build_preview(path)


if __name__ == "__main__":
    unittest.main()
