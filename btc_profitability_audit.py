"""Strict out-of-sample profitability audit for KXBTC15M probability predictions.

This tool evaluates already-generated, point-in-time model probabilities against
official CF-BRTI outcomes and recorded executable asks. It never places orders.
A PASS is a research result only, never live-trading authorization.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import random
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

FEE_RATE = 0.07
MIN_NET_EDGE = 0.07
REQUIRED = {
    "market_ticker", "data_source", "feature_asof_utc", "decision_time_utc",
    "settlement_time_utc", "brti_open_avg", "brti_close_avg",
    "yes_ask", "no_ask", "model_probability",
}


class AuditDataError(ValueError):
    pass


def _timestamp(value: str, field: str) -> datetime:
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        raise AuditDataError(f"Invalid {field}: {value!r}") from None
    if result.tzinfo is None:
        raise AuditDataError(f"{field} must include a timezone.")
    return result.astimezone(timezone.utc)


def _number(row, field: str) -> float:
    try:
        result = float(row[field])
    except (KeyError, TypeError, ValueError):
        raise AuditDataError(f"Missing or invalid numeric field: {field}") from None
    if not math.isfinite(result):
        raise AuditDataError(f"Non-finite numeric field: {field}")
    return result


def fee_cents(price: float) -> int:
    # General Kalshi taker-fee estimate, rounded up to a cent per contract.
    return math.ceil(FEE_RATE * price * (1.0 - price) * 100.0 - 1e-12)


def load_rows(path: str | Path):
    with open(path, newline="", encoding="utf-8-sig") as stream:
        reader = csv.DictReader(stream)
        missing = sorted(REQUIRED - set(reader.fieldnames or []))
        if missing:
            raise AuditDataError("Missing CSV columns: " + ", ".join(missing))
        raw = list(reader)
    rows, seen = [], set()
    for line, item in enumerate(raw, start=2):
        ticker = (item.get("market_ticker") or "").strip()
        if not ticker or ticker in seen:
            raise AuditDataError(f"Missing or duplicate ticker at line {line}.")
        seen.add(ticker)
        if (item.get("data_source") or "").strip().upper() != "CF_BRTI":
            raise AuditDataError(f"Line {line}: data_source must be CF_BRTI.")
        feature_at = _timestamp(item["feature_asof_utc"], "feature_asof_utc")
        decision_at = _timestamp(item["decision_time_utc"], "decision_time_utc")
        settled_at = _timestamp(item["settlement_time_utc"], "settlement_time_utc")
        if feature_at > decision_at or decision_at >= settled_at:
            raise AuditDataError(f"Line {line}: invalid feature/decision/settlement order.")
        opening = _number(item, "brti_open_avg")
        closing = _number(item, "brti_close_avg")
        if opening <= 0 or closing <= 0 or opening == closing:
            raise AuditDataError(f"Line {line}: BRTI averages must be positive and non-tied.")
        yes_ask, no_ask = _number(item, "yes_ask"), _number(item, "no_ask")
        probability = _number(item, "model_probability")
        if not 0.01 <= yes_ask <= 0.99 or not 0.01 <= no_ask <= 0.99:
            raise AuditDataError(f"Line {line}: asks must be between 0.01 and 0.99.")
        if not 0.0 <= probability <= 1.0:
            raise AuditDataError(f"Line {line}: model_probability must be in [0,1].")
        rows.append({
            "ticker": ticker, "decision_at": decision_at,
            "day": decision_at.date().isoformat(),
            "label": int(closing > opening),
            "yes_ask": yes_ask, "no_ask": no_ask, "probability": probability,
        })
    rows.sort(key=lambda row: row["decision_at"])
    return rows


def _percentile(values, fraction):
    ordered = sorted(values)
    if not ordered:
        return None
    position = (len(ordered) - 1) * fraction
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return ordered[low]
    return ordered[low] * (high - position) + ordered[high] * (position - low)


def _daily_block_bootstrap(trades, repetitions=5000, seed=20261225):
    """Resample whole UTC trading days to preserve within-day dependence."""
    by_day = defaultdict(list)
    for trade in trades:
        by_day[trade["day"]].append(trade["pnl_cents"])
    days = list(by_day.values())
    if len(days) < 20:
        return {"days": len(days), "lower_95_cents": None, "upper_95_cents": None}
    rng = random.Random(seed)
    samples = []
    for _ in range(repetitions):
        total = 0
        for _ in days:
            total += sum(rng.choice(days))
        samples.append(total)
    return {
        "days": len(days),
        "lower_95_cents": _percentile(samples, 0.025),
        "upper_95_cents": _percentile(samples, 0.975),
        "repetitions": repetitions,
        "method": "UTC-day block bootstrap",
    }


def audit(rows, train_fraction=0.70, repetitions=5000):
    if not 0.50 <= train_fraction <= 0.85:
        raise ValueError("train_fraction must be between 0.50 and 0.85.")
    if len(rows) < 100:
        raise AuditDataError("At least 100 unique settled markets are required.")
    split = int(len(rows) * train_fraction)
    train, holdout = rows[:split], rows[split:]
    if len(train) < 50 or len(holdout) < 30:
        raise AuditDataError("Insufficient chronological train or holdout rows.")
    if train[-1]["decision_at"] >= holdout[0]["decision_at"]:
        raise AuditDataError("Chronological split failed.")

    labels = [row["label"] for row in holdout]
    probabilities = [row["probability"] for row in holdout]
    prevalence = sum(labels) / len(labels)
    brier = sum((p-y)**2 for p, y in zip(probabilities, labels)) / len(labels)
    baseline = sum((prevalence-y)**2 for y in labels) / len(labels)

    trades = []
    for row in holdout:
        p = row["probability"]
        yes_edge = p - row["yes_ask"] - fee_cents(row["yes_ask"]) / 100
        no_edge = (1-p) - row["no_ask"] - fee_cents(row["no_ask"]) / 100
        candidates = []
        if yes_edge >= MIN_NET_EDGE:
            candidates.append(("yes", row["yes_ask"], yes_edge))
        if no_edge >= MIN_NET_EDGE:
            candidates.append(("no", row["no_ask"], no_edge))
        if not candidates:
            continue
        side, ask, _ = max(candidates, key=lambda candidate: candidate[2])
        won = bool(row["label"]) if side == "yes" else not bool(row["label"])
        pnl = (100 if won else 0) - round(ask * 100) - fee_cents(ask)
        trades.append({"day": row["day"], "side": side, "pnl_cents": pnl})

    pnl = sum(trade["pnl_cents"] for trade in trades)
    bootstrap = _daily_block_bootstrap(trades, repetitions=repetitions)
    gates = {
        "at_least_500_holdout_markets": len(holdout) >= 500,
        "at_least_100_holdout_trades": len(trades) >= 100,
        "positive_fee_inclusive_holdout_pnl": pnl > 0,
        "brier_better_than_holdout_prevalence_baseline": brier < baseline,
        "at_least_20_independent_utc_days": bootstrap["days"] >= 20,
        "positive_95_percent_daily_block_bootstrap_lower_bound":
            bootstrap["lower_95_cents"] is not None and bootstrap["lower_95_cents"] > 0,
    }
    return {
        "status": "PASS" if all(gates.values()) else "NOT_VALIDATED",
        "live_trading_eligible": False,
        "train_markets": len(train),
        "holdout_markets": len(holdout),
        "holdout_start_utc": holdout[0]["decision_at"].isoformat(),
        "holdout_end_utc": holdout[-1]["decision_at"].isoformat(),
        "holdout_brier": brier,
        "prevalence_baseline_brier": baseline,
        "holdout_trade_count": len(trades),
        "holdout_net_pnl_cents_one_contract_each": pnl,
        "holdout_average_pnl_cents_per_trade": pnl / len(trades) if trades else None,
        "daily_block_bootstrap": bootstrap,
        "minimum_net_edge_after_fee": MIN_NET_EDGE,
        "validation_gates": gates,
        "limitations": [
            "CF-BRTI provenance, contract settlement alignment, and quote executability must be independently verified.",
            "The supplied probabilities must have been generated without training on holdout data.",
            "Recorded asks do not guarantee fills; queue priority, latency, slippage, and market impact can reduce returns.",
            "A PASS is historical research evidence, not a guarantee of future profit or permission to trade live.",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description="Audit out-of-sample BTC 15-minute strategy profitability.")
    parser.add_argument("--input", required=True, help="CSV with point-in-time probabilities and official CF-BRTI labels")
    parser.add_argument("--train-fraction", type=float, default=0.70)
    parser.add_argument("--bootstrap-repetitions", type=int, default=5000)
    args = parser.parse_args()
    result = audit(load_rows(args.input), args.train_fraction, args.bootstrap_repetitions)
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
