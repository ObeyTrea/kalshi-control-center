import unittest

from btc_storage import validation_database_url


class ValidationDatabaseRoutingTests(unittest.TestCase):
    def test_prefers_dedicated_validation_database(self):
        env = {
            "BTC_VALIDATION_DB": "postgresql://neon.example/kalshi_ledger",
            "LIVE_RISK_DB": "postgresql://render.example/kalshi_risk_ledger",
        }
        self.assertEqual(validation_database_url(env), env["BTC_VALIDATION_DB"])

    def test_falls_back_to_existing_risk_database(self):
        env = {"LIVE_RISK_DB": "postgresql://render.example/kalshi_risk_ledger"}
        self.assertEqual(validation_database_url(env), env["LIVE_RISK_DB"])

    def test_rejects_missing_or_invalid_database_urls(self):
        self.assertIsNone(validation_database_url({}))
        self.assertIsNone(validation_database_url({"BTC_VALIDATION_DB": "not-a-url"}))



if __name__ == "__main__":
    unittest.main()
