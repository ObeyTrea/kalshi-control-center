import unittest

from btc_prediction import _best, fair_yes_probability


class BTCPredictionModelTests(unittest.TestCase):
    def test_at_target_is_fifty_fifty(self):
        self.assertAlmostEqual(fair_yes_probability(100000, 100000, 300, 10), 0.5)

    def test_spot_above_target_increases_yes_probability(self):
        p = fair_yes_probability(101000, 100000, 300, 10)
        self.assertGreater(p, 0.5)
        self.assertLess(p, 1.0)

    def test_spot_below_target_decreases_yes_probability(self):
        p = fair_yes_probability(99000, 100000, 300, 10)
        self.assertLess(p, 0.5)
        self.assertGreater(p, 0.0)

    def test_invalid_horizon_rejected(self):
        with self.assertRaises(ValueError):
            fair_yes_probability(100000, 100000, 0, 10)

    def test_best_bid_ignores_empty_and_bad_levels(self):
        self.assertEqual(_best([["0.45", "0"], ["bad", "1"], ["0.44", "3"]]), 0.44)


if __name__ == "__main__":
    unittest.main()
