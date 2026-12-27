import unittest

from position_reconciliation import reconcile_position_books


class PositionReconciliationTests(unittest.TestCase):
    def test_separate_books_without_overlap(self):
        result = reconcile_position_books(
            [{"ticker": "KXBTC15M-A", "position_fp": "1"}],
            [{"ticker": "KXBTC15M-B", "settled": False}],
        )
        self.assertEqual(result["status"], "SEPARATE_BOOKS_NO_TICKER_OVERLAP")
        self.assertEqual(result["exchange_only_tickers"], ["KXBTC15M-A"])
        self.assertEqual(result["paper_only_tickers"], ["KXBTC15M-B"])
        self.assertTrue(result["books_remain_separate"])
        self.assertFalse(result["ledger_written"])

    def test_overlap_is_flagged_not_netted(self):
        result = reconcile_position_books(
            [{"market_ticker": "KXBTC15M-A"}],
            [{"ticker": "KXBTC15M-A", "settled": False}],
        )
        self.assertEqual(result["status"], "TICKER_OVERLAP_REVIEW")
        self.assertEqual(result["same_ticker_in_both_books"], ["KXBTC15M-A"])
        self.assertFalse(result["quantities_or_pnl_netted"])

    def test_settled_paper_trade_is_excluded(self):
        result = reconcile_position_books(
            [],
            [{"ticker": "KXBTC15M-A", "settled": True}],
        )
        self.assertEqual(result["status"], "NO_OPEN_POSITIONS")
        self.assertEqual(result["paper_open_ticker_count"], 0)

    def test_truncated_source_is_incomplete(self):
        result = reconcile_position_books(
            [{"ticker": "KXBTC15M-A"}],
            [],
            account_truncated=True,
        )
        self.assertEqual(result["status"], "INCOMPLETE")
        self.assertFalse(result["coverage_complete"])

    def test_empty_tickers_are_ignored(self):
        result = reconcile_position_books([{}], [{"settled": False}])
        self.assertEqual(result["status"], "NO_OPEN_POSITIONS")


if __name__ == "__main__":
    unittest.main()
