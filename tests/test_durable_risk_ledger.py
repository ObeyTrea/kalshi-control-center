import unittest
from durable_risk_ledger import DurableLedgerConfigError, PostgresDailyRiskLedger


class DurableLedgerConfigTests(unittest.TestCase):
    def test_rejects_local_paths_and_non_postgres_urls(self):
        for value in ("", "/var/data/risk.sqlite3", "sqlite:///risk.db", "https://example.com/db"):
            with self.subTest(value=value):
                with self.assertRaises(DurableLedgerConfigError):
                    PostgresDailyRiskLedger(value, connect=lambda _: None)

    def test_requires_host_and_credentials(self):
        for value in ("postgresql:///db", "postgresql://localhost/db", "postgresql://user@localhost/db"):
            with self.subTest(value=value):
                with self.assertRaises(DurableLedgerConfigError):
                    PostgresDailyRiskLedger(value, connect=lambda _: None)


if __name__ == "__main__":
    unittest.main()
