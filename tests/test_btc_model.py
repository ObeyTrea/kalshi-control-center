import csv
import math
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from btc_model import DatasetError, LogisticModel, load_dataset, validate, fee_cents, execution_cost


def synthetic_rows(n=700):
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = []
    for i in range(n):
        signal = math.sin(i * 0.17)
        y = int(signal > 0)
        decision = base + timedelta(minutes=15*i)
        rows.append({
            "ticker": f"KXBTC15M-{i}",
            "decision_time": decision,
            "x": [signal, signal*.8, signal*.6, .5+abs(signal), signal*.3, 600.0, signal*8],
            "y": y, "yes_ask": .48, "no_ask": .48,
        })
    return rows


class BTCModelTests(unittest.TestCase):
    def test_logistic_model_learns_monotonic_signal(self):
        rows = synthetic_rows(120)
        model = LogisticModel(epochs=1200).fit([r["x"] for r in rows], [r["y"] for r in rows])
        probs = model.predict_proba([[.9,.7,.5,1,.3,600,7],[-.9,-.7,-.5,1,-.3,600,-7]])
        self.assertGreater(probs[0], probs[1])

    def test_fee_is_rounded_up(self):
        self.assertEqual(fee_cents(.42), 2)

    def test_execution_cost_uses_rounded_up_executable_price_for_fee(self):
        cost = execution_cost(0.401, slippage_cents=1)
        self.assertEqual(cost, {
            "price_cents": 41, "fee_cents": 2,
            "slippage_cents": 1, "all_in_cents": 44,
        })

    def test_validation_is_chronological_and_never_live_eligible(self):
        result = validate(synthetic_rows())
        self.assertEqual(result["test_markets"], 210)
        self.assertFalse(result["live_trading_eligible"])
        self.assertEqual(result["status"], "NOT_VALIDATED")


    def test_holdout_pnl_includes_configured_slippage(self):
        rows = synthetic_rows(700)
        no_slippage = validate(rows, slippage_cents=0)
        with_slippage = validate(rows, slippage_cents=2)
        self.assertEqual(with_slippage["assumed_slippage_cents_per_contract"], 2)
        self.assertLessEqual(
            with_slippage["net_pnl_cents_one_contract_each"],
            no_slippage["net_pnl_cents_one_contract_each"]
        )
        self.assertFalse(with_slippage["live_trading_eligible"])

    def test_invalid_slippage_is_rejected(self):
        for value in (-1, 1.5, True, 11):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    validate(synthetic_rows(120), slippage_cents=value)


    def test_csv_rejects_non_brtI_source_and_lookahead(self):
        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        row = {
            "market_ticker": "KXBTC15M-1", "data_source": "COINBASE",
            "feature_asof_utc": base.isoformat(),
            "decision_time_utc": (base+timedelta(minutes=1)).isoformat(),
            "settlement_time_utc": (base+timedelta(minutes=15)).isoformat(),
            "brti_open_avg": "90000", "brti_close_avg": "90001",
            "yes_ask": ".45", "no_ask": ".55",
            "ret_1m": ".01", "ret_3m": ".02", "ret_5m": ".03",
            "vol_5m": ".2", "book_imbalance": ".1",
            "seconds_left": "600", "spot_vs_open_bps": "1",
        }
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample.csv"
            with path.open("w", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(row))
                writer.writeheader()
                for i in range(100):
                    copy = dict(row)
                    copy["market_ticker"] = f"KXBTC15M-{i}"
                    writer.writerow(copy)
            with self.assertRaises(DatasetError):
                load_dataset(path)

    def test_csv_rejects_feature_timestamp_after_decision(self):
        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        row = {
            "market_ticker": "KXBTC15M-1", "data_source": "CF_BRTI",
            "feature_asof_utc": (base+timedelta(minutes=2)).isoformat(),
            "decision_time_utc": (base+timedelta(minutes=1)).isoformat(),
            "settlement_time_utc": (base+timedelta(minutes=15)).isoformat(),
            "brti_open_avg": "90000", "brti_close_avg": "90001",
            "yes_ask": ".45", "no_ask": ".55",
            "ret_1m": ".01", "ret_3m": ".02", "ret_5m": ".03",
            "vol_5m": ".2", "book_imbalance": ".1",
            "seconds_left": "600", "spot_vs_open_bps": "1",
        }
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample.csv"
            with path.open("w", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(row))
                writer.writeheader()
                for i in range(100):
                    copy = dict(row)
                    copy["market_ticker"] = f"KXBTC15M-{i}"
                    writer.writerow(copy)
            with self.assertRaises(DatasetError):
                load_dataset(path)


if __name__ == "__main__":
    unittest.main()
