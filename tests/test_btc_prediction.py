import unittest
from btc_prediction import _best, fair_yes_probability, PredictionDataError, _parse_time


class PredictionMathTests(unittest.TestCase):
    def test_fair_probability_is_bounded_and_monotonic_with_spot(self):
        low = fair_yes_probability(99, 100, 300, 0.1)
        high = fair_yes_probability(101, 100, 300, 0.1)
        self.assertGreater(high, low)
        self.assertGreaterEqual(low, 0)
        self.assertLessEqual(high, 1)

    def test_invalid_horizon_and_volatility_are_rejected(self):
        for seconds, sigma in ((0, 1), (-1, 1), (10, 0), (10, -1)):
            with self.subTest(seconds=seconds, sigma=sigma), self.assertRaises(ValueError):
                fair_yes_probability(100, 100, seconds, sigma)

    def test_orderbook_best_bid_ignores_empty_and_malformed_levels(self):
        self.assertEqual(_best([[0.2, 1], [0.5, 2], [0.9, 0], ["bad", 1], [0.4]]), 0.5)
        self.assertIsNone(_best([]))
        self.assertIsNone(_best(None))


    def test_candidate_side_requires_minimum_edge(self):
        from btc_prediction import candidate_side_from_edge
        self.assertEqual(candidate_side_from_edge(0.03), "yes")
        self.assertEqual(candidate_side_from_edge(-0.03), "no")
        self.assertIsNone(candidate_side_from_edge(0.0299))
        self.assertIsNone(candidate_side_from_edge(-0.0299))

    def test_market_time_requires_value_and_parses_utc(self):
        with self.assertRaises(PredictionDataError):
            _parse_time(None)
        self.assertGreater(_parse_time("2030-01-01T00:00:00Z"), 0)


if __name__ == "__main__":
    unittest.main()
