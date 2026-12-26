import unittest

from production_lifecycle import _find_order, reconcile_reservation, run_production_reconciliation


TICKER = "KXBTC15M-TEST-00"


def reservation():
    return {
        "client_order_id": "btc-sentinel-test-001",
        "ticker": TICKER,
        "exchange_order_id": None,
        "filled_count": "0",
        "remaining_count": "1",
    }


def order(status="executed", fill_count="1.00", remaining="0.00"):
    return {
        "order_id": "kalshi-order-001",
        "client_order_id": "btc-sentinel-test-001",
        "ticker": TICKER,
        "status": status,
        "fill_count_fp": fill_count,
        "remaining_count_fp": remaining,
    }


def market(result=None):
    return {"market": {
        "ticker": TICKER,
        "status": "determined" if result else "open",
        "result": result,
        "settlement_ts": "2026-12-26T10:15:00Z" if result else None,
    }}


class ProductionLifecycleTests(unittest.TestCase):
    def test_full_fill_and_official_settlement_reconcile(self):
        update = reconcile_reservation(
            reservation(), order(),
            [{"order_id": "kalshi-order-001", "ticker": TICKER, "count_fp": "1.00"}],
            market("yes"),
        )
        self.assertEqual(update["state"], "reconciled")
        self.assertEqual(update["filled_count"], "1.00")
        self.assertEqual(update["response_json"]["reconciliation"]["official_market_result"], "yes")

    def test_partial_fill_cancel_waits_for_official_settlement(self):
        update = reconcile_reservation(
            reservation(), order(status="canceled", fill_count="0.40", remaining="0.60"),
            [{"order_id": "kalshi-order-001", "ticker": TICKER, "count_fp": "0.40"}],
            market(),
        )
        self.assertEqual(update["state"], "accepted")
        self.assertEqual(update["filled_count"], "0.40")
        self.assertEqual(update["remaining_count"], "0.60")

    def test_unfilled_cancel_is_terminal_without_market_settlement(self):
        update = reconcile_reservation(
            reservation(), order(status="canceled", fill_count="0", remaining="1"),
            [], market(),
        )
        self.assertEqual(update["state"], "reconciled")

    def test_identity_mismatch_fails_closed(self):
        wrong = dict(order(), ticker="KXBTC15M-WRONG")
        update = reconcile_reservation(reservation(), wrong, [], market())
        self.assertEqual(update["state"], "unknown")
        self.assertEqual(update["response_json"]["reconciliation"]["status"], "identity_mismatch")

    def test_restart_recovery_matches_client_order_id_and_persists(self):
        candidate = reservation()
        updates = []
        calls = []

        class Ledger:
            def reconciliation_candidates(self):
                return [candidate]
            def mark_outcome(self, *args):
                updates.append(args)

        def private_get(path):
            calls.append(path)
            if path.startswith("/portfolio/orders?"):
                return {"orders": [order()], "cursor": None}
            if path.startswith("/portfolio/fills?"):
                return {"fills": [{
                    "order_id": "kalshi-order-001", "ticker": TICKER,
                    "count_fp": "1.00"
                }], "cursor": None}
            if path == "/markets/" + TICKER:
                return market("no")
            raise AssertionError("unexpected read path: " + path)

        result = run_production_reconciliation(private_get, Ledger())
        self.assertEqual(result["status"], "RECONCILED")
        self.assertEqual(result["states"]["reconciled"], 1)
        self.assertEqual(updates[0][0], candidate["client_order_id"])
        self.assertEqual(updates[0][1], "reconciled")
        self.assertFalse(result["orders_submitted"])
        self.assertFalse(result["orders_cancelled"])
        self.assertTrue(all(not path.startswith(("POST ", "DELETE ")) for path in calls))

    def test_partial_cancel_reconciles_after_official_market_settlement(self):
        update = reconcile_reservation(
            reservation(), order(status="canceled", fill_count="0.40", remaining="0.60"),
            [{"order_id": "kalshi-order-001", "ticker": TICKER, "count_fp": "0.40"}],
            market("no"),
        )
        self.assertEqual(update["state"], "reconciled")
        self.assertEqual(update["filled_count"], "0.40")

    def test_restart_missing_order_stays_unknown_without_retrying_submission(self):
        candidate = reservation()
        updates = []

        class Ledger:
            def reconciliation_candidates(self):
                return [candidate]
            def mark_outcome(self, *args):
                updates.append(args)

        def private_get(path):
            if path.startswith("/portfolio/orders?"):
                return {"orders": [], "cursor": None}
            raise AssertionError("fills or market must not be queried without a matched order")

        result = run_production_reconciliation(private_get, Ledger())
        self.assertEqual(result["states"]["unknown"], 1)
        self.assertEqual(updates[0][1], "unknown")
        self.assertFalse(result["orders_submitted"])

    def test_direct_order_lookup_server_error_does_not_fall_back_to_history(self):
        candidate = dict(reservation(), exchange_order_id="kalshi-order-001")
        calls = []

        class ApiError(Exception):
            code = 500

        def private_get(path):
            calls.append(path)
            raise ApiError("server error")

        with self.assertRaises(ApiError):
            _find_order(private_get, candidate)
        self.assertEqual(calls, ["/portfolio/orders/kalshi-order-001"])

    def test_direct_order_lookup_404_falls_back_to_client_order_history(self):
        candidate = dict(reservation(), exchange_order_id="kalshi-order-001")
        calls = []

        class NotFound(Exception):
            code = 404

        def private_get(path):
            calls.append(path)
            if path == "/portfolio/orders/kalshi-order-001":
                raise NotFound("not found")
            if path.startswith("/portfolio/orders?"):
                return {"orders": [order()], "cursor": None}
            raise AssertionError("unexpected request: " + path)

        found = _find_order(private_get, candidate)
        self.assertEqual(found["order_id"], "kalshi-order-001")
        self.assertEqual(len(calls), 2)

    def test_fill_with_missing_or_wrong_market_identity_fails_closed(self):
        update = reconcile_reservation(
            reservation(), order(),
            [{"order_id": "kalshi-order-001", "count_fp": "1.00"}],
            market("yes"),
        )
        self.assertEqual(update["state"], "unknown")
        self.assertEqual(update["response_json"]["reconciliation"]["status"],
                         "fill_identity_mismatch")

    def test_fill_count_must_match_exchange_report_exactly(self):
        update = reconcile_reservation(
            reservation(), order(fill_count="1.01"),
            [{"order_id": "kalshi-order-001", "ticker": TICKER, "count_fp": "1.00"}],
            market("yes"),
        )
        self.assertEqual(update["state"], "unknown")
        self.assertEqual(update["response_json"]["reconciliation"]["status"],
                         "fill_count_mismatch")

    def test_no_pending_reservations_performs_no_exchange_calls(self):
        class Ledger:
            def reconciliation_candidates(self):
                return []
        def fail(_path):
            raise AssertionError("exchange must not be called")
        result = run_production_reconciliation(fail, Ledger())
        self.assertEqual(result["status"], "NO_PENDING_RESERVATIONS")
        self.assertFalse(result["execution_allowed"])


if __name__ == "__main__":
    unittest.main()
