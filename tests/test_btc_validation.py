import unittest
from btc_validation import evaluate_observations, record_observation, validation_status


class FakeCursor:
    def __init__(self):
        self.calls = []
        self.result = (0, 0)
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def execute(self, query, params=None):
        self.calls.append((query, params))
    def fetchone(self):
        if len(self.calls) == 1:
            return self.result
        return (0,)
    def fetchall(self):
        return []


class FakeConnection:
    def __init__(self): self.cur = FakeCursor()
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def cursor(self): return self.cur


class BtcValidationTests(unittest.TestCase):
    def setUp(self):
        self.connection = FakeConnection()
    def connector(self, _url):
        return self.connection

    def test_observation_is_persisted_without_outcome_claim(self):
        prediction = {
            "market_ticker": "KXBTC15M-TEST",
            "generated_at_utc": "2026-12-25T20:00:00+00:00",
            "close_time_utc": "2026-12-25T20:15:00+00:00",
            "candidate_side": "yes",
            "yes_ask": 0.51, "no_ask": 0.50,
            "features": {"feature_asof_utc": "2026-12-25T20:00:00+00:00"},
        }
        self.assertTrue(record_observation(prediction, "postgresql://test", self.connector))
        sql = " ".join(call[0] for call in self.connection.cur.calls)
        self.assertIn("INSERT INTO btc_signal_observations", sql)
        statements = [call[0] for call in self.connection.cur.calls]
        self.assertEqual(statements[0], "SELECT pg_advisory_xact_lock(867530916)")
        insert_sql = next(statement for statement in statements if "INSERT INTO btc_signal_observations" in statement)
        self.assertNotIn("settlement_outcome", insert_sql)

    def test_missing_database_fails_closed(self):
        self.assertFalse(record_observation({}, database_url=""))
        status = validation_status(database_url="")
        self.assertEqual(status["status"], "DATA_STORE_UNAVAILABLE")
        self.assertFalse(status["execution_allowed"])

    def test_validation_never_promotes_collector_to_trade_approval(self):
        status = validation_status("postgresql://test", self.connector)
        self.assertEqual(status["status"], "NOT_VALIDATED")
        self.assertIsNone(status["fee_and_slippage_adjusted_pnl_cents"])
        self.assertEqual(status["holdout_markets"], 0)
        self.assertEqual(status["qualifying_holdout_trades"], 0)
        self.assertFalse(status["execution_allowed"])

    def test_validation_uses_earliest_preclose_official_observation_per_market(self):
        validation_status("postgresql://test", self.connector)
        selection_query = next(call[0] for call in self.connection.cur.calls
                               if "SELECT DISTINCT ON (market_ticker)" in call[0])
        self.assertIn("SELECT DISTINCT ON (market_ticker)", selection_query)
        self.assertIn("generated_at_utc < settlement_time_utc", selection_query)
        self.assertIn("settlement_source = 'KALSHI_OFFICIAL'", selection_query)
        self.assertIn("yes_ask IS NOT NULL", selection_query)
        self.assertIn("no_ask IS NOT NULL", selection_query)
        self.assertIn("yes_ask BETWEEN 0.01 AND 0.99", selection_query)
        self.assertIn("no_ask BETWEEN 0.01 AND 0.99", selection_query)
        self.assertIn("settlement_data_source", selection_query)
        self.assertIn("= 'CF_BRTI'", selection_query)
        self.assertIn("jsonb_typeof(prediction_json->'model_yes_probability') = 'number'", selection_query)
        self.assertIn("model_yes_probability')::numeric BETWEEN 0 AND 1", selection_query)
        self.assertIn("quote_observed_at_utc", selection_query)
        self.assertIn("feature_asof_utc <= generated_at_utc", selection_query)
        self.assertIn("ORDER BY market_ticker, generated_at_utc ASC", selection_query)

    def test_validation_uses_percentage_edge_and_separate_score_provenance(self):
        row = {
            "market_ticker": "KXBTC15M-VALIDATION",
            "time": "2026-12-26T10:15:00+00:00",
            "settlement_time_utc": "2026-12-26T10:15:00+00:00",
            "generated_at_utc": "2026-12-26T10:10:00+00:00",
            "feature_asof_utc": "2026-12-26T10:09:58+00:00",
            "quote_observed_at_utc": "2026-12-26T10:09:59+00:00",
            "quote_snapshot_observed_at_utc": "2026-12-26T10:09:59+00:00",
            "quote_snapshot_source": "KALSHI_PUBLIC_ORDERBOOK",
            "yes_ask_depth": 100,
            "no_ask_depth": 100,
            "settlement_outcome": "yes",
            "settlement_source": "KALSHI_OFFICIAL",
            "data_source": "CF_BRTI",
            "yes_ask": 0.55,
            "no_ask": 0.46,
            "model_yes_probability": 0.60,
            "market_midpoint_probability": 0.545,
            "candidate_side": "yes",
            "signal_strength_score": 55,
        }
        result = evaluate_observations([row])
        self.assertEqual(result["qualifying_holdout_trades"], 1)
        self.assertEqual(result["paper_entry_edge_eligibility_percentage_range"], {
            "minimum": 1.0, "maximum": 999.0,
            "inclusive": True, "unit": "directional percentage points",
        })
        self.assertEqual(result["signal_strength_score_provenance_range"], {
            "minimum": 1, "maximum": 999, "is_entry_threshold": False,
        })
        self.assertEqual(result["max_all_in_cost_cents_per_contract"], 100000)
        self.assertFalse(result["execution_allowed"])

    def test_validation_excludes_missing_or_post_prediction_quote_timestamp(self):
        row = {
            "market_ticker": "KXBTC15M-BAD-QUOTE",
            "time": "2026-12-26T10:15:00+00:00",
            "settlement_time_utc": "2026-12-26T10:15:00+00:00",
            "generated_at_utc": "2026-12-26T10:10:00+00:00",
            "feature_asof_utc": "2026-12-26T10:09:58+00:00",
            "quote_observed_at_utc": "2026-12-26T10:10:01+00:00",
            "settlement_outcome": "yes",
            "settlement_source": "KALSHI_OFFICIAL",
            "data_source": "CF_BRTI",
            "yes_ask": 0.55,
            "no_ask": 0.46,
            "model_yes_probability": 0.60,
            "market_midpoint_probability": 0.545,
            "candidate_side": "yes",
        }
        result = evaluate_observations([row])
        self.assertEqual(result["qualifying_holdout_trades"], 0)
        self.assertEqual(result["holdout_markets"], 0)

    def test_missing_executable_depth_does_not_count_as_a_qualifying_trade(self):
        row = {
            "market_ticker": "KXBTC15M-NO-DEPTH",
            "generated_at_utc": "2026-12-26T10:10:00+00:00",
            "feature_asof_utc": "2026-12-26T10:09:58+00:00",
            "quote_observed_at_utc": "2026-12-26T10:09:59+00:00",
            "quote_snapshot_observed_at_utc": "2026-12-26T10:09:59+00:00",
            "quote_snapshot_source": "KALSHI_PUBLIC_ORDERBOOK",
            "yes_ask_depth": None,
            "no_ask_depth": 100,
            "settlement_time_utc": "2026-12-26T10:15:00+00:00",
            "settlement_outcome": "yes",
            "settlement_source": "KALSHI_OFFICIAL",
            "data_source": "CF_BRTI",
            "yes_ask": 0.55,
            "no_ask": 0.46,
            "model_yes_probability": 0.60,
            "market_midpoint_probability": 0.545,
            "candidate_side": "yes",
        }
        result = evaluate_observations([row])
        self.assertEqual(result["holdout_markets"], 1)
        self.assertEqual(result["qualifying_holdout_trades"], 0)
        self.assertIsNone(result["fee_and_slippage_adjusted_pnl_cents"])

    def test_post_prediction_or_non_orderbook_snapshot_does_not_count_trade(self):
        base = {
            "market_ticker": "KXBTC15M-BAD-BOOK",
            "generated_at_utc": "2026-12-26T10:10:00+00:00",
            "feature_asof_utc": "2026-12-26T10:09:58+00:00",
            "quote_observed_at_utc": "2026-12-26T10:09:59+00:00",
            "quote_snapshot_observed_at_utc": "2026-12-26T10:10:01+00:00",
            "quote_snapshot_source": "KALSHI_PUBLIC_ORDERBOOK",
            "yes_ask_depth": 100,
            "no_ask_depth": 100,
            "settlement_time_utc": "2026-12-26T10:15:00+00:00",
            "settlement_outcome": "yes",
            "settlement_source": "KALSHI_OFFICIAL",
            "data_source": "CF_BRTI",
            "yes_ask": 0.55,
            "no_ask": 0.46,
            "model_yes_probability": 0.60,
            "market_midpoint_probability": 0.545,
            "candidate_side": "yes",
        }
        result = evaluate_observations([base])
        self.assertEqual(result["qualifying_holdout_trades"], 0)
        base["quote_snapshot_observed_at_utc"] = "2026-12-26T10:09:59+00:00"
        base["quote_snapshot_source"] = "UNVERIFIED_FEED"
        result = evaluate_observations([base])
        self.assertEqual(result["qualifying_holdout_trades"], 0)


    def test_validation_accepts_only_integer_signal_scores_from_one_through_999(self):
        base = {
            "market_ticker": "KXBTC15M-SCORE-BOUNDARY",
            "time": "2026-12-26T10:15:00+00:00",
            "settlement_time_utc": "2026-12-26T10:15:00+00:00",
            "generated_at_utc": "2026-12-26T10:10:00+00:00",
            "feature_asof_utc": "2026-12-26T10:09:58+00:00",
            "quote_observed_at_utc": "2026-12-26T10:09:59+00:00",
            "quote_snapshot_observed_at_utc": "2026-12-26T10:09:59+00:00",
            "quote_snapshot_source": "KALSHI_PUBLIC_ORDERBOOK",
            "yes_ask_depth": 100,
            "no_ask_depth": 100,
            "settlement_outcome": "yes",
            "settlement_source": "KALSHI_OFFICIAL",
            "data_source": "CF_BRTI",
            "yes_ask": 0.55,
            "no_ask": 0.46,
            "model_yes_probability": 0.60,
            "market_midpoint_probability": 0.545,
            "candidate_side": "yes",
        }
        for score in (1, 999):
            with self.subTest(score=score):
                row = dict(base, signal_strength_score=score)
                result = evaluate_observations([row])
                self.assertEqual(result["qualifying_holdout_trades"], 1)

        for score in (0, 1000, True, 1.0, None):
            with self.subTest(score=score):
                row = dict(base, signal_strength_score=score)
                result = evaluate_observations([row])
                self.assertEqual(result["qualifying_holdout_trades"], 0)


if __name__ == "__main__":
    unittest.main()
