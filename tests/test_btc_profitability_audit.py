import unittest
from datetime import datetime, timedelta, timezone

from btc_profitability_audit import AuditDataError, audit, fee_cents, load_rows


class ProfitabilityAuditTests(unittest.TestCase):
    def test_fee_is_rounded_up(self):
        self.assertGreaterEqual(fee_cents(0.50), 1)

    def test_rejects_lookahead(self):
        import tempfile
        from pathlib import Path
        csv_text = (
            "market_ticker,data_source,feature_asof_utc,decision_time_utc,settlement_time_utc,"
            "brti_open_avg,brti_close_avg,yes_ask,no_ask,model_probability\n"
            "KXBTC15M-X,CF_BRTI,2026-01-02T00:02:00Z,2026-01-02T00:01:00Z,"
            "2026-01-02T00:15:00Z,100,101,0.40,0.60,0.70\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.csv"
            path.write_text(csv_text)
            with self.assertRaises(AuditDataError):
                load_rows(path)

    def test_small_sample_never_passes(self):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        rows = []
        for index in range(100):
            decision = start + timedelta(minutes=15 * index)
            rows.append({
                "ticker": str(index), "decision_at": decision,
                "day": decision.date().isoformat(), "label": index % 2,
                "yes_ask": 0.45, "no_ask": 0.45,
                "probability": 0.5,
            })
        result = audit(rows, repetitions=100)
        self.assertEqual(result["status"], "NOT_VALIDATED")
        self.assertFalse(result["live_trading_eligible"])
        self.assertFalse(result["validation_gates"]["at_least_500_holdout_markets"])


if __name__ == "__main__":
    unittest.main()
