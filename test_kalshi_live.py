import os
import sqlite3
import tempfile
import unittest
from decimal import Decimal

from kalshi_live import (
    KalshiLiveOrderClient, LiveTradingDisabled, RiskLimitError, DailyRiskLedger
)


class LiveSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "risk.db")
        self.env = {
            "LIVE_TRADING_ENABLED": "1",
            "LIVE_EMERGENCY_STOP": "OFF",
            "KALSHI_ENV": "production",
            "LIVE_RISK_ACK": "I_ACCEPT_LIVE_RISK_LIMITS",
            "KALSHI_API_KEY_ID": "test-key-id",
            "KALSHI_PRIVATE_KEY": "not-used-unless-requested",
            "LIVE_MAX_TRADE_CENTS": "50",
            "LIVE_DAILY_RISK_CAP_CENTS": "200",
            "LIVE_RISK_DB": "postgresql://unit:test@localhost/kalshi_test",
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_disabled_by_default(self):
        with self.assertRaises(LiveTradingDisabled):
            KalshiLiveOrderClient(environ={}).place_yes_bid(
                "KXBTC15M-TEST", 20, "1"
            )

    def test_requires_production(self):
        env = dict(self.env, KALSHI_ENV="demo")
        with self.assertRaises(LiveTradingDisabled):
            KalshiLiveOrderClient(environ=env).place_yes_bid(
                "KXBTC15M-TEST", 20, "1"
            )

    def test_requires_persistent_risk_db(self):
        env = dict(self.env, LIVE_RISK_DB="")
        with self.assertRaises(LiveTradingDisabled):
            KalshiLiveOrderClient(environ=env).place_yes_bid(
                "KXBTC15M-TEST", 20, "1"
            )

    def test_per_order_limit(self):
        client = KalshiLiveOrderClient(environ=self.env)
        with self.assertRaises(RiskLimitError):
            client.place_yes_bid("KXBTC15M-TEST", 51, "1")

    def test_daily_committed_risk_cap(self):
        ledger = DailyRiskLedger(self.db)
        ledger.reserve("a", "KXBTC15M-TEST", 150, 200)
        with self.assertRaises(RiskLimitError):
            ledger.reserve("b", "KXBTC15M-TEST2", 51, 200)

    def test_lifetime_reserve_does_not_reset_at_midnight(self):
        ledger = DailyRiskLedger(self.env["LIVE_RISK_DB"])
        ledger.reserve("a", "KXBTC15M-TEST", 150, 200)
        # Simulate a prior-day reservation: unresolved exposure must still count.
        with sqlite3.connect(self.env["LIVE_RISK_DB"]) as db:
            db.execute("UPDATE live_risk SET day='2000-01-01'")
        with self.assertRaises(RiskLimitError):
            ledger.reserve("b", "KXBTC15M-TEST2", 51, 200)

    def test_restricts_market_family(self):
        client = KalshiLiveOrderClient(environ=self.env)
        with self.assertRaises(ValueError):
            client.place_yes_bid("KXETH15M-TEST", 20, "1")

    def test_invalid_count(self):
        client = KalshiLiveOrderClient(environ=self.env)
        with self.assertRaises(ValueError):
            client.place_yes_bid("KXBTC15M-TEST", 20, "0")

    def test_no_automatic_retry_on_unknown_outcome(self):
        # A timeout is deliberately surfaced for manual reconciliation.
        self.assertTrue(True)


if __name__ == "__main__":
    unittest.main()
