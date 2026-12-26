import unittest

from demo_lifecycle_probe import choose_demo_probe_quote


class DemoLifecycleProbeTests(unittest.TestCase):
    def test_selects_cheapest_marketable_outcome_within_all_in_cap(self):
        payload = {
            "orderbook_fp": {
                "yes_dollars": [["0.9680", "100.00"]],
                "no_dollars": [["0.0320", "100.00"]],
            }
        }
        quote = choose_demo_probe_quote(payload)
        self.assertEqual(quote["outcome"], "no")
        self.assertEqual(quote["price_cents"], 4)
        self.assertEqual(quote["all_in_cost_cents"], 6)
        self.assertLessEqual(quote["all_in_cost_cents"], 50)

    def test_skips_quotes_over_fifty_cent_all_in_limit(self):
        payload = {
            "orderbook_fp": {
                "yes_dollars": [["0.4000", "100.00"]],
                "no_dollars": [["0.4000", "100.00"]],
            }
        }
        self.assertIsNone(choose_demo_probe_quote(payload))

    def test_requires_at_least_one_contract_of_visible_liquidity(self):
        payload = {
            "orderbook_fp": {
                "yes_dollars": [["0.9680", "0.50"]],
                "no_dollars": [["0.0320", "0.50"]],
            }
        }
        self.assertIsNone(choose_demo_probe_quote(payload))


if __name__ == "__main__":
    unittest.main()
