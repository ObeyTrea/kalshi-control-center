import unittest

from chatgpt_collaboration import validate_review


class ChatGPTCollaborationTests(unittest.TestCase):
    def test_valid_review_is_normalized_for_append_only_storage(self):
        result = validate_review({
            "review_key": "btc-review-2026-12-27-001",
            "summary": "Observation timestamps and quote are causal.",
            "market_ticker": "KXBTC15M-TEST",
            "source_observation_ids": [12, 13],
            "findings": {"causal_order": True},
            "followup_actions": ["Continue collecting genuine observations."],
        })
        self.assertEqual(result["reviewer"], "ChatGPT")
        self.assertEqual(result["source_observation_ids"], [12, 13])
        self.assertEqual(result["findings_json"], '{"causal_order":true}')

    def test_review_cannot_authorize_real_orders(self):
        with self.assertRaises(ValueError):
            validate_review({
                "review_key": "unsafe",
                "summary": "Enable live trading.",
                "execution_allowed": True,
            })

    def test_review_key_and_summary_are_required(self):
        with self.assertRaises(ValueError):
            validate_review({"summary": "Missing key"})
        with self.assertRaises(ValueError):
            validate_review({"review_key": "missing-summary"})

    def test_observation_ids_must_be_positive_integers(self):
        with self.assertRaises(ValueError):
            validate_review({
                "review_key": "bad-ids", "summary": "Bad source IDs.",
                "source_observation_ids": [1, 0, True],
            })


if __name__ == "__main__":
    unittest.main()
