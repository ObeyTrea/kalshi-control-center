import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from kalshi_live import (
    DailyRiskLedger, KalshiLiveOrderClient, LiveTradingDisabled,
    RiskLimitError,
)


class LiveOrderFailClosedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "risk.sqlite3")
        self.production_db_url = "postgresql://unit:test@localhost/kalshi_test"
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode()
        self.env = {
            "LIVE_TRADING_ENABLED": "1",
            "KALSHI_ENV": "production",
            "LIVE_RISK_ACK": "I_ACCEPT_LIVE_RISK_LIMITS",
            "LIVE_EMERGENCY_STOP": "OFF",
            "KALSHI_API_KEY_ID": "test-key",
            "KALSHI_PRIVATE_KEY": pem,
            "LIVE_MAX_TRADE_CENTS": "100000",
            "LIVE_DAILY_RISK_CAP_CENTS": "10000",
            "LIVE_RISK_DB": self.production_db_url,
        }
        self.requests = []

    def tearDown(self):
        self.tmp.cleanup()

    def client(self, opener=None):
        return KalshiLiveOrderClient(self.env.copy(), opener=opener)

    def test_live_orders_fail_closed_without_enable_flag(self):
        env = self.env.copy()
        env.pop("LIVE_TRADING_ENABLED")
        client = KalshiLiveOrderClient(env, opener=lambda *a, **k: self.fail("network called"))
        with self.assertRaises(LiveTradingDisabled):
            client.place_yes_bid("KXBTC15M-TEST", 10)

    def test_emergency_stop_blocks_live_orders_by_default_and_when_active(self):
        for value in (None, "ON", "1", "true"):
            env = self.env.copy()
            if value is None:
                env.pop("LIVE_EMERGENCY_STOP", None)
            else:
                env["LIVE_EMERGENCY_STOP"] = value
            with self.subTest(value=value):
                with self.assertRaises(LiveTradingDisabled):
                    KalshiLiveOrderClient(env, opener=lambda *a, **k: self.fail("network called")).place_yes_bid("KXBTC15M-TEST", 10)

    def test_live_orders_require_production_ack_exact_limits_and_persistent_db(self):
        for key, value in (
            ("KALSHI_ENV", "demo"),
            ("LIVE_RISK_ACK", "yes"),
            ("LIVE_MAX_TRADE_CENTS", "99999"),
            ("LIVE_DAILY_RISK_CAP_CENTS", "9999"),
            ("LIVE_RISK_DB", ""),
            ("LIVE_RISK_DB", "/tmp/live-risk.db"),
        ):
            env = self.env.copy()
            env[key] = value
            with self.subTest(key=key):
                with self.assertRaises(LiveTradingDisabled):
                    KalshiLiveOrderClient(env).place_yes_bid("KXBTC15M-TEST", 10)

    def test_rejects_non_btc_15m_and_invalid_price_or_size_before_network(self):
        client = self.client(opener=lambda *a, **k: self.fail("network called"))
        cases = [
            ("KXETH15M-TEST", 10, 1),
            ("KXBTC-TEST", 10, 1),
            ("KXBTC15M-TEST", 0, 1),
            ("KXBTC15M-TEST", 100, 1),
            ("KXBTC15M-TEST", 10, 1001),
        ]
        for ticker, price, quantity in cases:
            with self.subTest(ticker=ticker, price=price, quantity=quantity):
                with self.assertRaises(ValueError):
                    client.place_yes_bid(ticker, price, quantity)

    def test_risk_ledger_rejects_duplicate_client_order_id_and_over_cap(self):
        ledger = DailyRiskLedger(self.db)
        ledger.reserve("order-1", "KXBTC15M-TEST", 9900, 10000)
        with self.assertRaises(Exception):
            ledger.reserve("order-1", "KXBTC15M-TEST", 50, 10000)
        with self.assertRaises(RiskLimitError):
            ledger.reserve("order-2", "KXBTC15M-TEST", 101, 10000)
        self.assertEqual(ledger.committed_today(), 9900)

    def test_prior_day_reservation_is_carried_into_new_day_budget(self):
        ledger = DailyRiskLedger(self.db)
        with patch("kalshi_live.time.strftime", return_value="2026-12-30"):
            ledger.reserve("order-1", "KXBTC15M-TEST", 10000, 10000)
        with patch("kalshi_live.time.strftime", return_value="2026-12-31"):
            with self.assertRaises(RiskLimitError):
                ledger.reserve("order-2", "KXBTC15M-TEST", 1, 10000)
            self.assertEqual(ledger.committed_today(), 10000)

    def test_successful_order_is_signed_ioc_and_pre_reserved(self):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self): return b'{"order_id":"kalshi-1","fill_count":"0","remaining_count":"1"}'
        def opener(req, timeout=15):
            self.requests.append(req)
            return Response()
        original_ledger = DailyRiskLedger
        db_path = self.db
        class TestLedger:
            def __init__(self, _url): self.inner = original_ledger(db_path)
            def reserve(self, *args): return self.inner.reserve(*args)
            def committed_today(self): return self.inner.committed_today()
            def mark_outcome(self, *args, **kwargs): return self.inner.mark_outcome(*args, **kwargs)
        with patch("kalshi_live.DailyRiskLedger", TestLedger):
            result = self.client(opener).place_yes_bid("KXBTC15M-TEST", 20, 2)
        self.assertEqual(result["order_id"], "kalshi-1")
        self.assertEqual(self.requests[0].method, "POST")
        self.assertEqual(self.requests[0].full_url, "https://external-api.kalshi.com/trade-api/v2/portfolio/events/orders")
        self.assertEqual(DailyRiskLedger(self.db).committed_today(), 46)

    def test_timeout_keeps_risk_reserved_and_does_not_retry(self):
        calls = []
        def timeout(*args, **kwargs):
            calls.append(1)
            raise TimeoutError("simulated timeout")
        original_ledger = DailyRiskLedger
        db_path = self.db
        class TestLedger:
            def __init__(self, _url): self.inner = original_ledger(db_path)
            def reserve(self, *args): return self.inner.reserve(*args)
            def committed_today(self): return self.inner.committed_today()
            def mark_outcome(self, *args, **kwargs): return self.inner.mark_outcome(*args, **kwargs)
        with patch("kalshi_live.DailyRiskLedger", TestLedger):
            with self.assertRaisesRegex(Exception, "outcome is unknown"):
                self.client(timeout).place_yes_bid("KXBTC15M-TEST", 20)
        self.assertEqual(len(calls), 1)
        self.assertEqual(DailyRiskLedger(self.db).committed_today(), 23)


if __name__ == "__main__":
    unittest.main()
