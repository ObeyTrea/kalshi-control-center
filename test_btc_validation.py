import unittest

from btc_prediction import signal_strength_score
from btc_validation import evaluate_observations, _fee_cents


def sample_row(index, *, outcome="yes", probability=0.90,
               yes_ask=0.45, no_ask=0.55, source="KALSHI_OFFICIAL",
               data_source="CF_BRTI"):
    return {
        "market_ticker": f"KXBTC15M-TEST-{index:04d}",
        "generated_at_utc": f"2026-01-{(index % 28) + 1:02d}T00:10:00+00:00",
        "feature_asof_utc": f"2026-01-{(index % 28) + 1:02d}T00:09:58+00:00",
        "quote_observed_at_utc": f"2026-01-{(index % 28) + 1:02d}T00:09:59+00:00",
        "quote_snapshot_observed_at_utc": f"2026-01-{(index % 28) + 1:02d}T00:09:59+00:00",
        "quote_snapshot_source": "KALSHI_PUBLIC_ORDERBOOK",
        "yes_ask_depth": 100,
        "no_ask_depth": 100,
        "settlement_time_utc": f"2026-01-{(index % 28) + 1:02d}T00:15:00+00:00",
        "settlement_outcome": outcome,
        "settlement_source": source,
        "data_source": data_source,
        "yes_ask": yes_ask,
        "no_ask": no_ask,
        "model_yes_probability": probability,
        "market_midpoint_probability": 0.50,
        "candidate_side": ("yes" if probability > 0.50 else
                           "no" if probability < 0.50 else None),
        "signal_strength_score": signal_strength_score(probability - 0.50),
    }


class BTCObservationValidationTests(unittest.TestCase):
    def test_fee_and_slippage_are_deducted_from_holdout_pnl(self):
        rows = [sample_row(i) for i in range(10)]
        result = evaluate_observations(rows)
        self.assertEqual(result["holdout_markets"], 3)
        self.assertEqual(result["qualifying_holdout_trades"], 3)
        self.assertEqual(result["fee_and_slippage_adjusted_pnl_cents"], 156)
        self.assertEqual(_fee_cents(0.50), 2)
        self.assertEqual(result["status"], "NOT_VALIDATED")
        self.assertFalse(result["execution_allowed"])

    def test_uses_earliest_snapshot_once_per_market(self):
        rows = [sample_row(i) for i in range(10)]
        baseline = evaluate_observations(rows)

        later = sample_row(9, probability=0.99, yes_ask=0.80, no_ask=0.20)
        later["generated_at_utc"] = "2026-01-10T00:12:00+00:00"
        later["feature_asof_utc"] = "2026-01-10T00:11:58+00:00"
        later["quote_observed_at_utc"] = "2026-01-10T00:11:59+00:00"
        later["quote_snapshot_observed_at_utc"] = "2026-01-10T00:11:59+00:00"
        rows.append(later)

        result = evaluate_observations(rows)
        self.assertEqual(result["holdout_markets"], baseline["holdout_markets"])
        self.assertEqual(
            result["qualifying_holdout_trades"],
            baseline["qualifying_holdout_trades"],
        )
        self.assertEqual(result["model_brier_score"], baseline["model_brier_score"])
        self.assertEqual(
            result["validation_observation_selection_rule"],
            "earliest eligible pre-settlement observation per market",
        )

    def test_exact_one_percent_directional_edge_is_eligible(self):
        rows = [sample_row(i, probability=0.51) for i in range(10)]
        result = evaluate_observations(rows)
        self.assertEqual(result["qualifying_holdout_trades"], 3)
        self.assertEqual(
            result["paper_entry_edge_eligibility_percentage_range"],
            {"minimum": 1.0, "maximum": 999.0,
             "inclusive": True, "unit": "directional percentage points"},
        )
        self.assertFalse(
            result["signal_strength_score_provenance_range"]["is_entry_threshold"]
        )

    def test_edge_below_one_percent_is_not_eligible(self):
        rows = [sample_row(i, probability=0.5099) for i in range(10)]
        result = evaluate_observations(rows)
        self.assertEqual(result["qualifying_holdout_trades"], 0)

    def test_missing_or_mismatched_recorded_candidate_side_is_not_promoted(self):
        missing = [sample_row(i) for i in range(10)]
        for row in missing:
            row.pop("candidate_side")
        result = evaluate_observations(missing)
        self.assertEqual(result["qualifying_holdout_trades"], 0)

        mismatched = [sample_row(i) for i in range(10)]
        for row in mismatched:
            row["candidate_side"] = "no"
        result = evaluate_observations(mismatched)
        self.assertEqual(result["qualifying_holdout_trades"], 0)

    def test_fee_uses_rounded_executable_cent_price(self):
        # 17.1¢ rounds up to 18¢; calculate the fee on 18¢, like paper fills.
        self.assertEqual(_fee_cents(0.171), 2)

    def test_no_trade_when_signal_score_is_zero(self):
        rows = [sample_row(i, probability=0.50) for i in range(10)]
        result = evaluate_observations(rows)
        self.assertEqual(result["qualifying_holdout_trades"], 0)
        self.assertIsNone(result["fee_and_slippage_adjusted_pnl_cents"])

    def test_all_in_cost_uses_one_thousand_dollar_paper_ceiling(self):
        rows = [sample_row(i, yes_ask=0.49, no_ask=0.51, probability=0.99)
                for i in range(10)]
        result = evaluate_observations(rows)
        self.assertEqual(result["qualifying_holdout_trades"], 3)
        self.assertEqual(result["fee_and_slippage_adjusted_pnl_cents"], 144)
        self.assertEqual(result["max_all_in_cost_cents_per_contract"], 100000)

    def test_excludes_nonofficial_or_non_brti_rows(self):
        rows = [sample_row(0, source="MODEL_GUESS"),
                sample_row(1, data_source="COINBASE"),
                sample_row(2, probability=0.51)]
        result = evaluate_observations(rows)
        self.assertEqual(result["holdout_markets"], 1)
        # The remaining CF-BRTI/official row has an explicit score and valid
        # executable snapshot, so the 1-999 rule correctly counts one trade.
        self.assertEqual(result["qualifying_holdout_trades"], 1)

    def test_missing_persisted_signal_score_does_not_qualify(self):
        rows = [sample_row(i) for i in range(10)]
        for row in rows:
            row.pop("signal_strength_score")
        result = evaluate_observations(rows)
        self.assertEqual(result["qualifying_holdout_trades"], 0)


if __name__ == "__main__":
    unittest.main()
