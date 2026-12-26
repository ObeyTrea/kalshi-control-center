import unittest
from btc_reference_benchmark import (
    BENCHMARK_ID, ReferenceBenchmarkError, build_reference_benchmark,
    parse_venue_price, record_reference_snapshot, benchmark_storage_status,
)


class FakeDBCursor:
    def __init__(self): self.calls=[]
    def __enter__(self): return self
    def __exit__(self,*args): return False
    def execute(self, query, params=None): self.calls.append((query,params))
    def fetchone(self): return (12, 9)


class FakeDB:
    def __init__(self): self.cur=FakeDBCursor()
    def __enter__(self): return self
    def __exit__(self,*args): return False
    def cursor(self): return self.cur


class ReferenceBenchmarkTests(unittest.TestCase):
    def test_parsers_validate_supported_venue_shapes(self):
        self.assertEqual(parse_venue_price("coinbase", {"price":"65000","time":"2026-12-26T00:00:00Z"})[0], 65000)
        self.assertEqual(parse_venue_price("kraken", {"result":{"XXBTZUSD":{"c":["65001","1"]}}})[0], 65001)
        self.assertEqual(parse_venue_price("bitstamp", {"last":"65002"})[0], 65002)
        self.assertEqual(parse_venue_price("gemini", {"last":"65003"})[0], 65003)
        self.assertIsNone(parse_venue_price("bitstamp", {"last":"NaN"})[0])

    def test_builds_median_from_multiple_venues(self):
        responses = {
            "coinbase": {"price":"65000","time":"2026-12-26T00:00:00Z"},
            "kraken": {"result":{"XXBTZUSD":{"c":["65010","1"]}}},
            "bitstamp": {"last":"65020"},
            "gemini": {"last":"65030"},
        }
        def getter(url):
            for venue, response in responses.items():
                if venue in url or (venue=="kraken" and "kraken.com" in url):
                    return response
            raise OSError("unavailable")
        # Use a current source timestamp to exercise the freshness check.
        import time
        now=time.time()
        responses["coinbase"]["time"]=__import__("datetime").datetime.fromtimestamp(now, __import__("datetime").timezone.utc).isoformat()
        result=build_reference_benchmark(getter, now=now)
        self.assertEqual(result["benchmark_id"], BENCHMARK_ID)
        self.assertEqual(result["benchmark_price_usd"], 65015)
        self.assertEqual(result["valid_venue_count"], 4)
        self.assertEqual(result["quality_status"], "PASS")
        self.assertFalse(result["execution_allowed"])

    def test_insufficient_sources_fails_closed(self):
        def getter(url):
            if "coinbase" in url:
                import datetime, time
                return {"price":"65000","time":datetime.datetime.fromtimestamp(time.time(),datetime.timezone.utc).isoformat()}
            raise OSError("offline")
        with self.assertRaises(ReferenceBenchmarkError):
            build_reference_benchmark(getter)

    def test_large_venue_disagreement_is_degraded(self):
        import datetime, time
        stamp=datetime.datetime.fromtimestamp(time.time(),datetime.timezone.utc).isoformat()
        responses={"coinbase":{"price":"65000","time":stamp},"kraken":{"result":{"X":{"c":["66000","1"]}}}}
        def getter(url):
            return responses["coinbase"] if "coinbase" in url else responses["kraken"]
        result=build_reference_benchmark(getter)
        self.assertEqual(result["quality_status"], "DEGRADED")
        self.assertFalse(result["usable_for_research"])
        self.assertFalse(result["execution_allowed"])

    def test_stale_coinbase_timestamp_is_rejected(self):
        responses={"coinbase":{"price":"65000","time":"2020-01-01T00:00:00Z"},"kraken":{"result":{"X":{"c":["65001","1"]}}}}
        def getter(url): return responses["coinbase"] if "coinbase" in url else responses["kraken"]
        with self.assertRaises(ReferenceBenchmarkError):
            build_reference_benchmark(getter)

    def test_database_persistence_is_optional_and_fail_closed(self):
        self.assertFalse(record_reference_snapshot({"benchmark_id":BENCHMARK_ID}, database_url=""))
        self.assertFalse(benchmark_storage_status(database_url="")["configured"])
        db=FakeDB()
        snapshot={"benchmark_id":BENCHMARK_ID,"benchmark_version":"1.0.0",
                  "generated_at_utc":"2026-12-26T00:00:00+00:00",
                  "benchmark_price_usd":65000,"quality_status":"PASS"}
        self.assertTrue(record_reference_snapshot(snapshot,"postgresql://test",lambda _:db))
        self.assertIn("btc_reference_benchmark_observations"," ".join(q for q,_ in db.cur.calls))
        status=benchmark_storage_status("postgresql://test",lambda _:db)
        self.assertEqual(status["stored_snapshots"],12)
        self.assertFalse(status["execution_allowed"])


if __name__ == "__main__":
    unittest.main()
