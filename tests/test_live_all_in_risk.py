import unittest
from decimal import Decimal

from kalshi_live import _risk_cost_breakdown


class LiveAllInRiskTests(unittest.TestCase):
    def test_one_contract_45_cents_reserves_fee_and_slippage(self):
        risk = _risk_cost_breakdown(Decimal("1.00"), 45)
        self.assertEqual(risk, {
            "principal_cents": 45,
            "estimated_fee_cents": 2,
            "estimated_slippage_cents": 1,
            "all_in_cents": 48,
        })

    def test_48_cent_price_has_51_cent_all_in_cost(self):
        risk = _risk_cost_breakdown(Decimal("1.00"), 48)
        self.assertEqual(risk["all_in_cents"], 51)
        self.assertGreater(risk["all_in_cents"], risk["principal_cents"])

    def test_fractional_contract_quantity_rounds_every_component_up(self):
        risk = _risk_cost_breakdown(Decimal("2.00"), 20)
        self.assertEqual(risk["principal_cents"], 40)
        self.assertEqual(risk["estimated_fee_cents"], 4)
        self.assertEqual(risk["estimated_slippage_cents"], 2)
        self.assertEqual(risk["all_in_cents"], 46)


if __name__ == "__main__":
    unittest.main()
