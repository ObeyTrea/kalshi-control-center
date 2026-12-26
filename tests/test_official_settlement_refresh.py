import unittest

from btc_official_settlements import (
    SETTLEMENT_REFRESH_SECONDS,
    settlement_refresh_delay,
)


class OfficialSettlementRefreshTests(unittest.TestCase):
    def test_successful_import_refreshes_each_quarter_hour(self):
        self.assertEqual(SETTLEMENT_REFRESH_SECONDS, 15 * 60)
        self.assertEqual(settlement_refresh_delay("IMPORTED"), 15 * 60)

    def test_partial_import_retries_after_five_minutes(self):
        self.assertEqual(settlement_refresh_delay("PARTIAL"), 5 * 60)

    def test_concurrent_import_retries_after_one_minute(self):
        self.assertEqual(settlement_refresh_delay("ALREADY_RUNNING"), 60)


if __name__ == "__main__":
    unittest.main()
