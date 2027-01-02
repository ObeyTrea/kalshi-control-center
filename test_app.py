import json
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlparse, parse_qs

import app


class KalshiReadOnlyMonitorTests(unittest.TestCase):
    def test_market_reads_use_production_read_only_host(self):
        self.assertEqual(
            app.API_BASE,
            "https://external-api-read.kalshi.com/trade-api/v2",
        )
        self.assertNotIn("external-api.kalshi.com", app.API_BASE)

    @patch("app.urllib.request.urlopen")
    def test_open_markets_requests_open_market_data(self, mocked_urlopen):
        response = Mock()
        response.read.return_value = json.dumps(
            {"markets": [{"ticker": "TEST"}]}
        ).encode("utf-8")
        mocked_urlopen.return_value.__enter__.return_value = response

        rows = app.get_open_markets()

        self.assertEqual(rows[0]["ticker"], "TEST")
        request = mocked_urlopen.call_args.args[0]
        parsed = urlparse(request.full_url)
        self.assertEqual(parsed.netloc, "external-api-read.kalshi.com")
        self.assertEqual(parsed.path, "/trade-api/v2/markets")
        self.assertEqual(parse_qs(parsed.query), {"limit": ["100"], "status": ["open"]})

    @patch.dict("os.environ", {
        "KALSHI_ENV": "production",
        "LIVE_MAX_TRADE_CENTS": "100000",
        "LIVE_DAILY_RISK_CAP_CENTS": "10000",
        "LIVE_EMERGENCY_STOP": "ON",
    }, clear=True)
    @patch("app.production_key_status", return_value={"ready_to_test": True})
    @patch("app.private_account_snapshot", return_value={"authenticated": True, "message": "read-only ok"})
    @patch("app.durable_ledger_status", return_value={"connected": True, "configured": True})
    def test_readiness_report_never_unlocks_live_trading(self, _ledger, _account, _key):
        report = app.production_readiness_snapshot()
        self.assertFalse(report["ready_for_live_trading"])
        self.assertFalse(report["live_trading_enabled"])
        self.assertTrue(report["checks"]["emergency_stop_active"])
        self.assertFalse(report["checks"]["complete_yes_no_order_lifecycle"])
        self.assertFalse(report["checks"]["strategy_validated_out_of_sample"])
        self.assertTrue(report["checks"]["live_switch_disabled"])

    @patch.dict("os.environ", {}, clear=True)
    @patch("app.production_key_status", return_value={"ready_to_test": False})
    @patch("app.private_account_snapshot", return_value={"authenticated": False})
    @patch("app.durable_ledger_status", return_value={"connected": False, "configured": False})
    def test_readiness_report_fails_closed_when_configuration_missing(self, _ledger, _account, _key):
        report = app.production_readiness_snapshot()
        self.assertFalse(report["ready_for_live_trading"])
        self.assertFalse(report["live_trading_enabled"])
        self.assertIn("risk_caps_configured", report["checks"])
        self.assertGreater(len(report["blockers"]), 0)


    @patch("app.private_account_snapshot", side_effect=AssertionError("account records must not be accessed"))
    @patch("app.production_key_status", return_value={"ready_to_test": False})
    @patch("app.durable_ledger_status", return_value={"connected": False, "configured": False})
    @patch("btc_validation.validation_status", return_value={"status": "UNAVAILABLE", "validation_gates": {}})
    def test_production_readiness_does_not_read_account_records(self, *_mocks):
        report = app.production_readiness_snapshot()
        self.assertFalse(report["checks"]["production_read_only_authentication"])
        self.assertFalse(report["execution_allowed"])
        self.assertIn("disabled", report["account_message"].lower())

    @patch("app.private_account_snapshot", side_effect=AssertionError("account records must not be accessed"))
    def test_account_reconciliation_is_disabled_without_exchange_reads(self, _account):
        report = app.account_position_reconciliation_snapshot()
        self.assertEqual(report["status"], "ACCOUNT_RECORD_ACCESS_DISABLED")
        self.assertFalse(report["account_records_accessed"])
        self.assertFalse(report["execution_allowed"])

    @patch("app.private_account_snapshot", side_effect=AssertionError("account records must not be accessed"))
    @patch("app.production_key_status", return_value={"ready_to_test": True})
    @patch("app.durable_ledger_status", return_value={"connected": True, "configured": True})
    @patch("btc_validation.validation_status", return_value={
        "status": "PASS",
        "validation_gates": {
            "at_least_500_out_of_sample_markets": True,
            "at_least_100_qualifying_holdout_trades": True,
            "positive_fee_and_slippage_adjusted_pnl": True,
            "model_brier_beats_market_midpoint_baseline": True,
        },
    })
    @patch.dict("os.environ", {
        "KALSHI_ENV": "production",
        "LIVE_MAX_TRADE_CENTS": "100000",
        "LIVE_DAILY_RISK_CAP_CENTS": "10000",
        "LIVE_EMERGENCY_STOP": "OFF",
        "LIVE_TRADING_ENABLED": "1",
        "LIVE_AUTO_TRADING_ENABLED": "1",
        "LIVE_RISK_ACK": "I_ACCEPT_LIVE_RISK_LIMITS",
    }, clear=True)
    def test_manual_live_order_gate_stays_blocked_without_approved_lifecycle(self, *_mocks):
        report = app.manual_live_order_authorization_snapshot()
        self.assertFalse(report["execution_allowed"])
        self.assertFalse(report["checks"]["production_read_only_authentication"])
        self.assertFalse(report["checks"]["complete_yes_no_order_lifecycle"])
        self.assertFalse(report["account_records_accessed"])
        self.assertTrue(any("lifecycle" in item.lower() for item in report["blockers"]))

    @patch("app.KalshiLiveOrderClient")
    @patch("app.manual_live_order_authorization_snapshot", return_value={
        "execution_allowed": False,
        "blockers": ["lifecycle gate is not validated"],
    })
    def test_manual_live_order_route_blocks_before_client_construction(self, _gate, client_class):
        handler = app.Handler.__new__(app.Handler)
        handler.path = "/api/live/orders"
        handler.authorized = Mock(return_value=True)
        handler.rate_ok = Mock(return_value=True)
        handler.read_json = Mock(return_value={
            "outcome": "yes", "ticker": "KXBTC15M-TEST", "price_cents": 1,
        })
        handler.json_response = Mock()
        handler.do_POST()
        handler.json_response.assert_called_once()
        self.assertEqual(handler.json_response.call_args.args[0], 423)
        self.assertFalse(handler.json_response.call_args.args[1]["execution_allowed"])
        client_class.assert_not_called()

    def test_no_order_submission_routes_or_real_order_calls(self):
        with open("app.py", encoding="utf-8") as source_file:
            handler_source = source_file.read().lower()
        self.assertIn("kalshidemoclient().create_order", handler_source)
        self.assertIn('self.path == "/api/demo/orders"', handler_source)
        self.assertNotIn("external-api.kalshi.com/trade-api/v2/portfolio/events/orders", handler_source)
        self.assertNotIn("external-api.kalshi.com", handler_source)
        # The dashboard is now a research-only monitor, not the retired
        # account/trading control center. Verify its allowed status reads and
        # explicit execution boundary instead of requiring stale UI copy.
        self.assertIn("btc research & collection monitor", handler_source)
        self.assertIn("/api/btc/storage/status", handler_source)
        self.assertIn("/api/btc/official-settlements/status", handler_source)
        self.assertIn("/api/btc/validation/status", handler_source)
        self.assertIn("/api/paper/status", handler_source)
        self.assertIn("does not read kalshi account balances", handler_source)
        self.assertIn("cannot submit or cancel demo or production orders", handler_source)
        self.assertIn("/api/btc/collect", handler_source)


    @patch("hourly_observation.collect_quarter_hour_cycle", return_value={
        "status": "COLLECTION_CYCLE_COMPLETED",
        "execution_allowed": False,
        "real_orders_sent": False,
    })
    @patch("hourly_observation.seconds_since_latest_collection", return_value=45)
    @patch("independent_public_btc_collector.recover_independent_public_btc_collection", return_value={
        "status": "SUCCESS",
        "execution_allowed": False,
        "real_orders_sent": False,
    })
    def test_watchdog_recovers_both_public_research_collectors(self, independent, slot_age, cf_cycle):
        handler = app.Handler.__new__(app.Handler)
        handler.path = "/api/btc/collect"
        handler.authorized = Mock(return_value=True)
        handler.rate_ok = Mock(return_value=True)
        handler.read_json = Mock(return_value={})
        handler.json_response = Mock()

        handler.do_POST()

        independent.assert_called_once_with()
        slot_age.assert_called_once_with()
        cf_cycle.assert_called_once_with(force=False)
        handler.json_response.assert_called_once()
        status, payload = handler.json_response.call_args.args
        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "RECOVERY_CHECK_COMPLETED")
        self.assertFalse(payload["execution_allowed"])
        self.assertFalse(payload["real_orders_sent"])

    @patch("hourly_observation.collect_quarter_hour_cycle")
    @patch("hourly_observation.seconds_since_latest_collection", return_value=420)
    @patch("independent_public_btc_collector.recover_independent_public_btc_collection", return_value={
        "status": "SUCCESS",
        "execution_allowed": False,
        "real_orders_sent": False,
    })
    def test_watchdog_does_not_run_cf_brti_outside_scheduled_slot_window(self, independent, slot_age, cf_cycle):
        handler = app.Handler.__new__(app.Handler)
        handler.path = "/api/btc/collect"
        handler.authorized = Mock(return_value=True)
        handler.rate_ok = Mock(return_value=True)
        handler.read_json = Mock(return_value={})
        handler.json_response = Mock()

        handler.do_POST()

        cf_cycle.assert_not_called()
        status, payload = handler.json_response.call_args.args
        self.assertEqual(status, 200)
        self.assertEqual(payload["cf_brti_validation"]["status"], "SKIPPED_OUTSIDE_SLOT_WINDOW")


if __name__ == "__main__":
    unittest.main()
