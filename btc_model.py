"""CF-BRTI-aligned, chronological BTC 15-minute model validation.

Input is a point-in-time CSV: one row per KXBTC15M market, with features
captured no later than decision_time_utc and official CF BRTI opening/closing
averages added only after settlement. This module never places orders.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
from datetime import datetime
from pathlib import Path

FEATURES = (
    "ret_1m", "ret_3m", "ret_5m", "vol_5m",
    "book_imbalance", "seconds_left", "spot_vs_open_bps",
)
REQUIRED = (
    "market_ticker", "data_source", "feature_asof_utc",
    "decision_time_utc", "settlement_time_utc",
    "brti_open_avg", "brti_close_avg", "yes_ask", "no_ask",
) + FEATURES
FEE_RATE = 0.07
EDGE_THRESHOLD = 0.07


class DatasetError(ValueError):
    pass


def _time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        raise DatasetError(f"Invalid ISO-8601 timestamp: {value!r}") from None
    if parsed.tzinfo is None:
        raise DatasetError("All timestamps must include a timezone.")
    return parsed


def _number(row, key):
    try:
        value = float(row[key])
    except (KeyError, TypeError, ValueError):
        raise DatasetError(f"Missing or non-numeric value in {key}.") from None
    if not math.isfinite(value):
        raise DatasetError(f"Non-finite value in {key}.")
    return value


def load_dataset(path: str | Path):
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        missing = sorted(set(REQUIRED) - set(reader.fieldnames or []))
        if missing:
            raise DatasetError("Missing CSV columns: " + ", ".join(missing))
        raw = list(reader)
    if len(raw) < 100:
        raise DatasetError("At least 100 settled markets are required to run a preliminary split test.")
    rows, seen = [], set()
    for line, item in enumerate(raw, start=2):
        ticker = (item.get("market_ticker") or "").strip()
        if not ticker or ticker in seen:
            raise DatasetError(f"Missing or duplicate market_ticker at CSV line {line}.")
        seen.add(ticker)
        if item["data_source"].strip().upper() != "CF_BRTI":
            raise DatasetError(f"CSV line {line}: data_source must be CF_BRTI.")
        feature_time = _time(item["feature_asof_utc"])
        decision_time = _time(item["decision_time_utc"])
        settlement_time = _time(item["settlement_time_utc"])
        if feature_time > decision_time:
            raise DatasetError(f"CSV line {line}: feature timestamp is after decision time (look-ahead).")
        if decision_time >= settlement_time:
            raise DatasetError(f"CSV line {line}: decision must precede settlement.")
        opening = _number(item, "brti_open_avg")
        closing = _number(item, "brti_close_avg")
        if opening <= 0 or closing <= 0 or opening == closing:
            raise DatasetError(f"CSV line {line}: BRTI averages must be positive and non-tied.")
        yes_ask, no_ask = _number(item, "yes_ask"), _number(item, "no_ask")
        if not (0.01 <= yes_ask <= 0.99 and 0.01 <= no_ask <= 0.99):
            raise DatasetError(f"CSV line {line}: executable YES/NO asks must be in [0.01, 0.99].")
        features = [_number(item, name) for name in FEATURES]
        if features[5] <= 0:
            raise DatasetError(f"CSV line {line}: seconds_left must be positive.")
        rows.append({
            "ticker": ticker, "decision_time": decision_time,
            "x": features, "y": int(closing > opening),
            "yes_ask": yes_ask, "no_ask": no_ask,
        })
    rows.sort(key=lambda row: row["decision_time"])
    return rows


class LogisticModel:
    """Small dependency-free L2 logistic regression; scaling is fit on train only."""
    def __init__(self, l2=1.0, learning_rate=0.05, epochs=2500):
        self.l2, self.learning_rate, self.epochs = l2, learning_rate, epochs

    @staticmethod
    def _sigmoid(z):
        z = max(-35.0, min(35.0, z))
        return 1.0 / (1.0 + math.exp(-z))

    def fit(self, x, y):
        n, width = len(x), len(x[0])
        self.means = [sum(row[j] for row in x) / n for j in range(width)]
        self.scales = []
        for j in range(width):
            variance = sum((row[j] - self.means[j]) ** 2 for row in x) / n
            self.scales.append(max(math.sqrt(variance), 1e-9))
        z = [[(row[j] - self.means[j]) / self.scales[j] for j in range(width)] for row in x]
        self.weights = [0.0] * width
        self.bias = math.log((sum(y) + 0.5) / (n - sum(y) + 0.5))
        for _ in range(self.epochs):
            grad = [0.0] * width
            bias_grad = 0.0
            for row, target in zip(z, y):
                error = self._sigmoid(self.bias + sum(a*b for a, b in zip(row, self.weights))) - target
                bias_grad += error
                for j, value in enumerate(row):
                    grad[j] += error * value
            self.bias -= self.learning_rate * bias_grad / n
            for j in range(width):
                self.weights[j] -= self.learning_rate * (grad[j] / n + self.l2 * self.weights[j] / n)
        return self

    def predict_proba(self, x):
        return [self._sigmoid(self.bias + sum(((v-self.means[j])/self.scales[j])*w
                    for j, (v, w) in enumerate(zip(row, self.weights)))) for row in x]


def fee_cents(price):
    # Kalshi general taker fee: ceil(7% * P * (1-P) * 100) for one contract.
    return math.ceil(FEE_RATE * price * (1.0-price) * 100.0 - 1e-12)


def execution_cost(price, slippage_cents=1):
    """Return conservative one-contract taker cost at the executable cent price."""
    numeric_price = float(price)
    if not math.isfinite(numeric_price) or not 0.01 <= numeric_price <= 0.99:
        raise ValueError("price must be finite and between 0.01 and 0.99.")
    if isinstance(slippage_cents, bool) or not isinstance(slippage_cents, int) or not 0 <= slippage_cents <= 10:
        raise ValueError("slippage_cents must be an integer from 0 through 10.")
    price_cents = math.ceil(numeric_price * 100.0 - 1e-12)
    fee = fee_cents(price_cents / 100.0)
    return {
        "price_cents": price_cents,
        "fee_cents": fee,
        "slippage_cents": slippage_cents,
        "all_in_cents": price_cents + fee + slippage_cents,
    }


def _auc(labels, probabilities):
    positives, negatives = sum(labels), len(labels) - sum(labels)
    if not positives or not negatives:
        return None
    pairs = sorted(zip(probabilities, labels))
    rank_sum, i = 0.0, 0
    while i < len(pairs):
        j = i + 1
        while j < len(pairs) and pairs[j][0] == pairs[i][0]:
            j += 1
        avg_rank = ((i + 1) + j) / 2.0
        rank_sum += avg_rank * sum(label for _, label in pairs[i:j])
        i = j
    return (rank_sum - positives*(positives+1)/2) / (positives*negatives)


def _max_drawdown(pnls):
    equity = peak = drawdown = 0
    for pnl in pnls:
        equity += pnl
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    return drawdown


def validate(rows, train_fraction=0.70, slippage_cents=1):
    if not 0.5 <= train_fraction <= 0.85:
        raise ValueError("train_fraction must be between 0.50 and 0.85.")
    if isinstance(slippage_cents, bool) or not isinstance(slippage_cents, int) or slippage_cents < 0 or slippage_cents > 10:
        raise ValueError("slippage_cents must be an integer from 0 through 10.")
    split = int(len(rows) * train_fraction + 1e-9)
    train, test = rows[:split], rows[split:]
    if len(train) < 50 or len(test) < 30:
        raise DatasetError("Need at least 50 training and 30 chronological test markets.")
    if train[-1]["decision_time"] >= test[0]["decision_time"]:
        raise DatasetError("Chronological split is invalid.")
    model = LogisticModel().fit([r["x"] for r in train], [r["y"] for r in train])
    probs = model.predict_proba([r["x"] for r in test])
    labels = [r["y"] for r in test]
    prevalence = sum(labels) / len(labels)
    brier = sum((p-y)**2 for p, y in zip(probs, labels)) / len(labels)
    baseline_brier = sum((prevalence-y)**2 for y in labels) / len(labels)
    logloss = -sum(y*math.log(max(p, 1e-12)) + (1-y)*math.log(max(1-p, 1e-12))
                   for p, y in zip(probs, labels)) / len(labels)
    correct = sum((p >= 0.5) == bool(y) for p, y in zip(probs, labels))
    trade_pnls, trade_wins = [], 0
    for row, p in zip(test, probs):
        options = []
        yes_cost = execution_cost(row["yes_ask"], slippage_cents)
        no_cost = execution_cost(row["no_ask"], slippage_cents)
        yes_net_edge = p - yes_cost["all_in_cents"] / 100.0
        no_net_edge = (1-p) - no_cost["all_in_cents"] / 100.0
        if yes_net_edge >= EDGE_THRESHOLD:
            options.append(("yes", yes_net_edge, yes_cost["all_in_cents"]))
        if no_net_edge >= EDGE_THRESHOLD:
            options.append(("no", no_net_edge, no_cost["all_in_cents"]))
        if not options:
            continue
        side, _net_edge, all_in_cents = max(options, key=lambda v: v[1])
        won = bool(row["y"]) if side == "yes" else not bool(row["y"])
        pnl = (100 if won else 0) - all_in_cents
        trade_pnls.append(pnl)
        trade_wins += int(won)
    count = len(trade_pnls)
    total_pnl = sum(trade_pnls)
    gates = {
        "at_least_500_out_of_sample_markets": len(test) >= 500,
        "at_least_100_executable_test_trades": count >= 100,
        "positive_fee_inclusive_test_pnl": total_pnl > 0,
        "brier_beats_constant_prevalence_baseline": brier < baseline_brier,
    }
    passed = all(gates.values())
    return {
        "status": "PASS" if passed else "NOT_VALIDATED",
        "live_trading_eligible": False,
        "model": "L2 logistic regression / chronological holdout",
        "features": list(FEATURES),
        "data_source_required": "CF_BRTI",
        "train_markets": len(train), "test_markets": len(test),
        "test_period_start_utc": test[0]["decision_time"].isoformat(),
        "test_period_end_utc": test[-1]["decision_time"].isoformat(),
        "test_accuracy": correct / len(test),
        "test_brier_score": brier,
        "baseline_brier_score": baseline_brier,
        "test_log_loss": logloss,
        "test_auc": _auc(labels, probs),
        "trade_count": count,
        "trade_win_rate": (trade_wins/count) if count else None,
        "net_pnl_cents_one_contract_each": total_pnl,
        "average_net_pnl_cents_per_trade": (total_pnl/count) if count else None,
        "max_drawdown_cents": _max_drawdown(trade_pnls),
        "edge_threshold_after_fee_and_slippage": EDGE_THRESHOLD,
        "assumed_slippage_cents_per_contract": slippage_cents,
        "validation_gates": gates,
        "limitations": [
            "CSV provenance and licensed BRTI data must be independently verified.",
            "A single chronological holdout is not proof of durable edge; repeat walk-forward tests across regimes.",
            "Backtest assumes the recorded ask was executable; queue position, latency and market impact may worsen fills.",
            "No live orders are submitted and this report never enables live trading.",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description="Validate a BTC 15-minute CF-BRTI model.")
    parser.add_argument("--input", required=True, help="Point-in-time CF_BRTI CSV dataset")
    parser.add_argument("--train-fraction", type=float, default=0.70)
    args = parser.parse_args()
    result = validate(load_dataset(args.input), args.train_fraction)
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
