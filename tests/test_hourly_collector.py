import contextlib
import io
import json
import os
import unittest
from unittest.mock import patch

from scripts import collect_hourly_btc


class HourlyCollectorTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(
            os.environ,
            {
                "BOT_BASE_URL": "https://example.invalid",
                "BOT_APP_USERNAME": "operator",
                "BOT_APP_PASSWORD": "test-secret",
            },
            clear=False,
        )
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_success_requires_persisted_observation_and_fail_closed_flags(self):
        responses = [
            {
                "market_ticker": "KXBTC15M-TEST",
                "candidate_side": "yes",
                "observation_persisted": True,
                "execution_allowed": False,
                "real_orders_sent": False,
            },
            {
                "status": "NOT_VALIDATED",
                "observations": 1,
                "labeled_markets": 0,
                "holdout_markets": 0,
                "execution_allowed": False,
            },
        ]
        output = io.StringIO()
        with patch.object(collect_hourly_btc, "get_json", side_effect=responses):
            with contextlib.redirect_stdout(output):
                result = collect_hourly_btc.main()
        self.assertEqual(result, 0)
        report = json.loads(output.getvalue())
        self.assertTrue(report["observation_persisted"])
        self.assertFalse(report["execution_allowed"])
        self.assertFalse(report["real_orders_sent"])

    def test_missing_secrets_fails_without_calling_endpoint(self):
        with patch.dict(os.environ, {"BOT_APP_USERNAME": "", "BOT_APP_PASSWORD": ""}):
            with patch.object(collect_hourly_btc, "get_json") as request:
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(collect_hourly_btc.main(), 2)
                request.assert_not_called()

    def test_unpersisted_observation_fails(self):
        response = {
            "market_ticker": "KXBTC15M-TEST",
            "observation_persisted": False,
            "execution_allowed": False,
            "real_orders_sent": False,
        }
        with patch.object(collect_hourly_btc, "get_json", return_value=response):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(collect_hourly_btc.main(), 1)


if __name__ == "__main__":
    unittest.main()
