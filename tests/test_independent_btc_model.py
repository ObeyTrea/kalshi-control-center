import unittest
from independent_btc import (
    IndependentSignalError, parse_coinbase_candles, build_features, choose_bias, candidate_side
)


def candles(closes, start=1_800_000_000):
    return [[start+i*60, p-1, p+1, p, p, 10] for i, p in enumerate(closes)]


class IndependentBtcTests(unittest.TestCase):
    def test_validates_and_sorts_candles(self):
        rows = candles([100, 101, 102, 103, 104, 105])
        parsed = parse_coinbase_candles(list(reversed(rows)), now=1_800_000_000+5*60+30)
        self.assertEqual([c["close"] for c in parsed], [100,101,102,103,104,105])

    def test_rejects_stale_or_short_feed(self):
        with self.assertRaises(IndependentSignalError):
            parse_coinbase_candles(candles([100,101,102,103,104]), now=1_800_000_000+5*60)
        with self.assertRaises(IndependentSignalError):
            parse_coinbase_candles(candles([100,101,102,103,104,105]), now=1_800_001_000)

    def test_rejects_nonfinite_prices(self):
        rows = candles([100,101,102,103,104,105])
        rows[-1][4] = float("nan")
        with self.assertRaises(IndependentSignalError):
            parse_coinbase_candles(rows, now=1_800_000_000+5*60+10)

    def test_features_are_finite_and_directional(self):
        up = build_features([{"close": p, "time": i+1} for i,p in enumerate([100,100.1,100.2,100.3,100.4,100.5])])
        down = build_features([{"close": p, "time": i+1} for i,p in enumerate([100,99.9,99.8,99.7,99.6,99.5])])
        self.assertGreater(up["directional_score"], 0)
        self.assertLess(down["directional_score"], 0)
        self.assertTrue(all(map(lambda x: isinstance(x, float), [up["spot_usd"], up["directional_score"]])))

    def test_bias_thresholds(self):
        self.assertEqual(choose_bias({"directional_score": 1.0}), "UP_BIAS")
        self.assertEqual(choose_bias({"directional_score": -1.0}), "DOWN_BIAS")
        self.assertEqual(choose_bias({"directional_score": 0.2}), "NO_CLEAR_BIAS")
        self.assertEqual(candidate_side("UP_BIAS"), "yes")
        self.assertEqual(candidate_side("DOWN_BIAS"), "no")
        self.assertIsNone(candidate_side("NO_CLEAR_BIAS"))

    def test_no_order_execution_contract(self):
        source = open("independent_btc.py", encoding="utf-8").read()
        self.assertIn('"execution_allowed": False', source)
        self.assertIn('"real_orders_sent": False', source)


if __name__ == "__main__":
    unittest.main()
