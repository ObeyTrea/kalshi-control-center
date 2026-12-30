import unittest
from datetime import datetime, timezone

from neon_paper_fill_lifecycle import PaperFillLifecycle


class FakeResult:
    def __init__(self, rows=None, row=None):
        self.rows = rows or []
        self.row = row

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.row


class FakeDatabase:
    def __init__(self):
        self.statements = []
        self.ledger = (1, 15, False, 0, None)
        self.order = (
            "order-49", "SETTLED", 49, "yes", 1, "no",
            datetime(2026, 12, 29, 11, 15, 1, tzinfo=timezone.utc),
        )

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql, params=None):
        self.statements.append((sql, params))
        if "SELECT order_id,status,local_trade_id,side,filled_qty" in sql:
            return FakeResult(rows=[self.order])
        if "SELECT quantity,cost_cents,settled,pnl_cents,settled_at" in sql:
            return FakeResult(row=self.ledger)
        if "UPDATE public.paper_trade_ledger" in sql:
            self.ledger = (1, 15, True, params[0], params[1])
        return FakeResult()


class PaperSettlementRecoveryTests(unittest.TestCase):
    def test_official_settlement_repairs_ledger_when_order_already_settled(self):
        db = FakeDatabase()
        lifecycle = PaperFillLifecycle.__new__(PaperFillLifecycle)
        lifecycle.database_url = "postgres://test"
        lifecycle.source_store = "kalshi-demo-monitor"
        lifecycle._connect = lambda _url: db

        result = lifecycle.mark_settled(
            "KXBTC15M-26DEC290615-15",
            "no",
            settled_at= int(datetime(2026, 12, 29, 11, 15, 1, tzinfo=timezone.utc).timestamp()),
        )

        self.assertEqual(result, [{
            "ticker": "KXBTC15M-26DEC290615-15",
            "quantity": 1,
            "pnl_cents": -15,
            "settled": True,
            "reconciled": True,
        }])
        self.assertTrue(db.ledger[2])
        self.assertEqual(db.ledger[3], -15)
        self.assertTrue(any(
            "UPDATE public.paper_trade_ledger" in sql
            for sql, _ in db.statements
        ))
        # The order was already marked SETTLED, so no duplicate transition event.
        self.assertFalse(any(
            "INSERT INTO public.btc_paper_order_events" in sql
            for sql, _ in db.statements
        ))

    def test_conflicting_official_outcome_fails_closed(self):
        db = FakeDatabase()
        lifecycle = PaperFillLifecycle.__new__(PaperFillLifecycle)
        lifecycle.database_url = "postgres://test"
        lifecycle.source_store = "kalshi-demo-monitor"
        lifecycle._connect = lambda _url: db

        with self.assertRaisesRegex(RuntimeError, "conflicts with the already-recorded paper order outcome"):
            lifecycle.mark_settled(
                "KXBTC15M-26DEC290615-15", "yes", settled_at=1798542901
            )


if __name__ == "__main__":
    unittest.main()
