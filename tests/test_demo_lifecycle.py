import unittest

from demo_lifecycle import reconcile_one


class FakeStore:
    def __init__(self):
        self.updates = []

    def update(self, client_order_id, **kwargs):
        self.updates.append((client_order_id, kwargs))


class FakeClient:
    def __init__(self, order, market=None, history=None, after_cancel=None):
        self.order = order
        self.market = market or {"market":{"status":"active","result":""}}
        self.history = history or {"orders":[]}
        self.after_cancel = after_cancel
        self.cancelled = []

    def get_order(self, order_id):
        if self.after_cancel is not None and self.cancelled:
            return {"order":self.after_cancel}
        return {"order":self.order}

    def list_orders(self, limit=100):
        return self.history

    def cancel_order(self, order_id, ticker):
        self.cancelled.append((order_id,ticker))
        return {"ok":True}

    def get_market(self, ticker):
        return self.market


class DemoLifecycleTests(unittest.TestCase):
    def record(self, order_id="order-1"):
        return {"client_order_id":"cid-1","ticker":"KXBTC15M-TEST",
                "exchange_order_id":order_id,"outcome":"yes","state":"open"}

    def test_partial_fill_cancels_remainder_then_refetches(self):
        client = FakeClient(
            {"status":"resting","fill_count_fp":"0.40","remaining_count_fp":"0.60"},
            after_cancel={"status":"canceled","fill_count_fp":"0.40","remaining_count_fp":"0.00"}
        )
        store = FakeStore()
        result = reconcile_one(client,store,self.record())
        self.assertEqual(client.cancelled,[("order-1","KXBTC15M-TEST")])
        self.assertEqual(result["state"],"awaiting_settlement")
        self.assertEqual(result["filled_count"],"0.40")
        self.assertEqual(str(store.updates[-1][1]["remaining"]),"0.00")

    def test_settlement_is_only_marked_from_final_market_result(self):
        client = FakeClient(
            {"status":"executed","fill_count_fp":"1.00","remaining_count_fp":"0.00"},
            market={"market":{"status":"settled","result":"yes"}}
        )
        store = FakeStore()
        result = reconcile_one(client,store,self.record())
        self.assertEqual(result["state"],"settled")
        self.assertEqual(result["settlement_result"],"yes")
        self.assertEqual(store.updates[-1][1]["state"],"settled")

    def test_restart_recovers_order_by_client_order_id_without_resubmitting(self):
        client = FakeClient(
            {"status":"executed","fill_count":"1","remaining_count":"0"},
            history={"orders":[{"client_order_id":"cid-1","order_id":"order-1",
                               "status":"executed","fill_count":"1","remaining_count":"0"}]}
        )
        store = FakeStore()
        record = self.record(order_id=None)
        result = reconcile_one(client,store,record)
        self.assertEqual(result["state"],"awaiting_settlement")
        self.assertEqual(store.updates[0][1]["order_id"],"order-1")
        self.assertFalse(hasattr(client,"create_order"))

    def test_unknown_order_is_never_retried(self):
        client = FakeClient({},history={"orders":[]})
        store = FakeStore()
        result = reconcile_one(client,store,self.record(order_id=None))
        self.assertEqual(result["state"],"unknown")
        self.assertFalse(result["retry_permitted"])
        self.assertEqual(store.updates[-1][1]["state"],"unknown")


    def test_open_remainder_stays_open_if_cancel_is_not_confirmed(self):
        client = FakeClient(
            {"status":"resting","fill_count_fp":"0.25","remaining_count_fp":"0.75"}
        )
        store = FakeStore()
        result = reconcile_one(client,store,self.record())
        self.assertEqual(client.cancelled,[("order-1","KXBTC15M-TEST")])
        self.assertEqual(result["state"],"open")
        self.assertEqual(result["filled_count"],"0.25")
        self.assertEqual(result["remaining_count"],"0.75")

    def test_fully_filled_order_is_not_cancelled(self):
        client = FakeClient(
            {"status":"executed","fill_count_fp":"1.00","remaining_count_fp":"0.00"}
        )
        store = FakeStore()
        result = reconcile_one(client,store,self.record())
        self.assertEqual(client.cancelled,[])
        self.assertEqual(result["state"],"awaiting_settlement")
        self.assertEqual(result["filled_count"],"1.00")

    def test_no_settlement_is_recorded_for_unfinalized_market(self):
        client = FakeClient(
            {"status":"executed","fill_count":"1","remaining_count":"0"},
            market={"market":{"status":"active","result":"yes"}}
        )
        store = FakeStore()
        result = reconcile_one(client,store,self.record())
        self.assertEqual(result["state"],"awaiting_settlement")
        self.assertIsNone(result["settlement_result"])

    def test_no_outcome_settlement_is_recorded_correctly(self):
        client = FakeClient(
            {"status":"executed","fill_count":"1","remaining_count":"0"},
            market={"market":{"status":"finalized","result":"no"}}
        )
        store = FakeStore()
        result = reconcile_one(client,store,self.record())
        self.assertEqual(result["state"],"settled")
        self.assertEqual(result["settlement_result"],"no")

    def test_order_identity_mismatch_fails_closed(self):
        client = FakeClient(
            {"ticker":"KXBTC15M-OTHER","client_order_id":"cid-1",
             "status":"executed","fill_count":"1","remaining_count":"0"}
        )
        with self.assertRaises(ValueError):
            reconcile_one(client,FakeStore(),self.record())


if __name__ == "__main__":
    unittest.main()
