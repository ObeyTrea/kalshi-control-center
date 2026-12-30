import os
import tempfile
import unittest

from kalshi_live import DailyRiskLedger, MAX_DAILY_RISK_CENTS, MAX_ORDER_CENTS, RiskLimitError


class LiveRiskLimitTests(unittest.TestCase):
    def test_declared_caps(self):
        self.assertEqual(MAX_ORDER_CENTS, 100000)
        self.assertEqual(MAX_DAILY_RISK_CENTS, 10000)

    def test_all_in_reservations_cannot_exceed_daily_budget(self):
        with tempfile.TemporaryDirectory() as folder:
            ledger = DailyRiskLedger(os.path.join(folder, "risk.sqlite"))
            ledger.reserve("first-order", "KXBTC15M-TEST-1", 10000, MAX_DAILY_RISK_CENTS)
            self.assertEqual(ledger.committed_today(), 10000)
            with self.assertRaises(RiskLimitError):
                ledger.reserve("second-order", "KXBTC15M-TEST-2", 1, MAX_DAILY_RISK_CENTS)
            self.assertEqual(ledger.committed_today(), 10000)


if __name__ == "__main__":
    unittest.main()
