import unittest
from btc_prediction import _best, fair_yes_probability, PredictionDataError, _parse_time, executable_orderbook_quotes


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


    def test_one_sided_orderbook_is_recordable_but_not_executable(self):
        quotes = executable_orderbook_quotes({
            "yes_dollars": [["0.9600", "100.00"]],
            "no_dollars": [],
        })
        self.assertFalse(quotes["executable"])
        self.assertIsNone(quotes["yes_ask"])
        self.assertAlmostEqual(quotes["no_ask"], 0.04)
        self.assertIsNotNone(quotes["reason"])

    def test_two_sided_orderbook_produces_executable_asks(self):
        quotes = executable_orderbook_quotes({
            "yes_dollars": [["0.9600", "100.00"]],
            "no_dollars": [["0.0300", "100.00"]],
        })
        self.assertTrue(quotes["executable"])
        self.assertAlmostEqual(quotes["yes_ask"], 0.97)
        self.assertAlmostEqual(quotes["no_ask"], 0.04)
        self.assertEqual(quotes["yes_ask_depth"], 100)
        self.assertEqual(quotes["no_ask_depth"], 100)

    def test_best_ask_depth_comes_from_opposite_side_best_bid(self):
        quotes = executable_orderbook_quotes({
            "yes_dollars": [["0.9500", "3.75"], ["0.9400", "99"]],
            "no_dollars": [["0.0400", "2.00"], ["0.0300", "90"]],
        })
        self.assertEqual(quotes["yes_ask_depth"], 2)
        self.assertEqual(quotes["no_ask_depth"], 3)

    def test_crossed_orderbook_fails_closed(self):
        with self.assertRaises(PredictionDataError):
            executable_orderbook_quotes({
                "yes_dollars": [["0.9800", "100.00"]],
                "no_dollars": [["0.0500", "100.00"]],
            })

    def test_signal_strength_score_covers_one_to_999_without_calling_it_percent(self):
        from btc_prediction import signal_strength_score
        self.assertEqual(signal_strength_score(0), 0)
        self.assertEqual(signal_strength_score(0.001), 1)
        self.assertEqual(signal_strength_score(-0.5), 500)
        self.assertEqual(signal_strength_score(1.0), 999)
        self.assertEqual(signal_strength_score(None), 0)

    def test_candidate_side_uses_any_nonzero_signal_score(self):
        from btc_prediction import candidate_side_from_edge
        self.assertEqual(candidate_side_from_edge(0.001), "yes")
        self.assertEqual(candidate_side_from_edge(-0.001), "no")
        self.assertIsNone(candidate_side_from_edge(0))
        self.assertIsNone(candidate_side_from_edge(None))

    def test_market_time_requires_value_and_parses_utc(self):
        with self.assertRaises(PredictionDataError):
            _parse_time(None)
        self.assertGreater(_parse_time("2030-01-01T00:00:00Z"), 0)


if __name__ == "__main__":
    unittest.main()
