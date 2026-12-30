import os
import unittest
from unittest.mock import patch

import app


class ProductionReadinessTests(unittest.TestCase):
    def _base_env(self):
        return patch.dict(os.environ, {
            "KALSHI_ENV": "production",
            "LIVE_MAX_TRADE_CENTS": "100000",
            "LIVE_DAILY_RISK_CAP_CENTS": "10000",
            "LIVE_EMERGENCY_STOP": "ON",
            "LIVE_TRADING_ENABLED": "0",
        }, clear=False)

    def test_strategy_gate_uses_real_validation_result_but_lifecycle_still_blocks_live(self):
        passed = {
            "status": "PASS",
            "validation_gates": {
                "at_least_500_out_of_sample_markets": True,
                "at_least_100_qualifying_holdout_trades": True,
                "positive_fee_and_slippage_adjusted_pnl": True,
                "model_brier_beats_market_midpoint_baseline": True,
            },
            "execution_allowed": False,
        }
        with self._base_env(), \
             patch.object(app, "production_key_status", return_value={"ready_to_test": True}), \
             patch.object(app, "private_account_snapshot", return_value={"authenticated": True}), \
             patch.object(app, "durable_ledger_status", return_value={"connected": True, "configured": True}), \
             patch("btc_validation.validation_status", return_value=passed):
            snapshot = app.production_readiness_snapshot()
        self.assertTrue(snapshot["checks"]["strategy_validated_out_of_sample"])
        self.assertFalse(snapshot["checks"]["complete_yes_no_order_lifecycle"])
        self.assertFalse(snapshot["ready_for_live_trading"])
        self.assertFalse(snapshot["live_trading_enabled"])

    def test_unvalidated_strategy_remains_a_readiness_blocker(self):
        not_passed = {
            "status": "NOT_VALIDATED",
            "validation_gates": {"at_least_500_out_of_sample_markets": False},
            "execution_allowed": False,
        }
        with self._base_env(), \
             patch.object(app, "production_key_status", return_value={"ready_to_test": True}), \
             patch.object(app, "private_account_snapshot", return_value={"authenticated": True}), \
             patch.object(app, "durable_ledger_status", return_value={"connected": True, "configured": True}), \
             patch("btc_validation.validation_status", return_value=not_passed):
            snapshot = app.production_readiness_snapshot()
        self.assertFalse(snapshot["checks"]["strategy_validated_out_of_sample"])
        self.assertFalse(snapshot["ready_for_live_trading"])


if __name__ == "__main__":
    unittest.main()
