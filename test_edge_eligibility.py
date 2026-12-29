import unittest

from paper_automation import (
    edge_eligibility_passes,
    edge_eligibility_percentage,
)


class EdgeEligibilityTests(unittest.TestCase):
    def test_inclusive_minimum_is_one_percent(self):
        self.assertEqual(edge_eligibility_percentage(0.01, "yes"), 1.0)
        self.assertTrue(edge_eligibility_passes(1.0))

    def test_no_side_uses_inverse_direction(self):
        self.assertEqual(edge_eligibility_percentage(-0.01, "no"), 1.0)
        self.assertTrue(edge_eligibility_passes(
            edge_eligibility_percentage(-0.01, "no")
        ))

    def test_opposite_direction_is_not_eligible(self):
        self.assertLess(edge_eligibility_percentage(-0.02, "yes"), 0)
        self.assertFalse(edge_eligibility_passes(
            edge_eligibility_percentage(-0.02, "yes")
        ))

    def test_values_below_one_percent_fail(self):
        self.assertFalse(edge_eligibility_passes(0.999999))

    def test_inclusive_maximum_is_999_percent(self):
        self.assertTrue(edge_eligibility_passes(999.0))

    def test_values_above_999_percent_fail(self):
        self.assertFalse(edge_eligibility_passes(999.000001))

    def test_non_finite_and_invalid_inputs_fail(self):
        self.assertIsNone(edge_eligibility_percentage(float("nan"), "yes"))
        self.assertIsNone(edge_eligibility_percentage(0.2, "unknown"))
        self.assertFalse(edge_eligibility_passes(float("inf")))
        self.assertFalse(edge_eligibility_passes(True))


if __name__ == "__main__":
    unittest.main()
