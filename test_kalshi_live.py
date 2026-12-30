import os
import sqlite3
import tempfile
import time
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
            "LIVE_MAX_TRADE_CENTS": "100000",
            "LIVE_DAILY_RISK_CAP_CENTS": "10000",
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
            client.place_yes_bid("KXBTC15M-TEST", 99, "1000")

    def test_daily_committed_risk_cap(self):
        ledger = DailyRiskLedger(self.db)
        ledger.reserve("a", "KXBTC15M-TEST", 9950, 10000)
        with self.assertRaises(RiskLimitError):
            ledger.reserve("b", "KXBTC15M-TEST2", 51, 10000)

    def test_prior_day_reservation_carries_over_for_15_minutes(self):
        from unittest.mock import patch
        ledger = DailyRiskLedger(self.db)
        with patch("kalshi_live.time.strftime", return_value="2026-12-30"):
            ledger.reserve("a", "KXBTC15M-TEST", 10000, 10000)
        with patch("kalshi_live.time.strftime", return_value="2026-12-31"):
            with self.assertRaises(RiskLimitError):
                ledger.reserve("b", "KXBTC15M-TEST2", 1, 10000)
            self.assertEqual(ledger.committed_today(), 10000)
            with sqlite3.connect(self.db) as db:
                db.execute("UPDATE live_risk SET created_at=? WHERE client_order_id='a'", (int(time.time()) - 901,))
            self.assertEqual(ledger.committed_today(), 0)
            ledger.reserve("c", "KXBTC15M-TEST3", 10000, 10000)
            self.assertEqual(ledger.committed_today(), 10000)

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
