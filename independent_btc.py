"""Independent BTC signal using public Coinbase spot candles and Kalshi quotes.

This is a research-only directional signal, not a settlement benchmark or a
calibrated probability model. It never places or cancels orders.
"""
from __future__ import annotations

import json
import math
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

KALSHI_READ = "https://external-api-read.kalshi.com/trade-api/v2"
COINBASE = "https://api.exchange.coinbase.com"
USER_AGENT = "Kalshi-Control-Center/1.0"
MIN_CANDLES = 6
MAX_CANDLE_AGE_SECONDS = 180
MIN_EDGE_SCORE = 0.75


class IndependentSignalError(RuntimeError):
    pass


def parse_coinbase_candles(payload, now=None):
    """Validate Coinbase [time, low, high, open, close, volume] candle rows."""
    now = time.time() if now is None else float(now)
    if not isinstance(payload, list):
        raise IndependentSignalError("Coinbase candle response is not a list.")
    by_time = {}
    for row in payload:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            continue
        try:
            stamp, low, high, opening, close, volume = (
                int(row[0]), *(float(v) for v in row[1:6])
            )
        except (TypeError, ValueError, OverflowError):
            continue
        vals = (low, high, opening, close, volume)
        if not all(math.isfinite(v) for v in vals):
            continue
        if stamp <= 0 or low <= 0 or high < low or opening <= 0 or close <= 0 or volume < 0:
            continue
        if stamp > now + 60 or now - stamp > 600:
            continue
        by_time[stamp] = {"time": stamp, "open": opening, "high": high,
                          "low": low, "close": close, "volume": volume}
    candles = [by_time[k] for k in sorted(by_time)]
    if len(candles) < MIN_CANDLES:
        raise IndependentSignalError("Fewer than six valid recent Coinbase one-minute candles.")
    if now - candles[-1]["time"] > MAX_CANDLE_AGE_SECONDS:
        raise IndependentSignalError("Coinbase spot candles are stale.")
    return candles


def build_features(candles):
    if len(candles) < MIN_CANDLES:
        raise IndependentSignalError("Insufficient candles for features.")
    closes = [float(c["close"]) for c in candles]
    if any(not math.isfinite(v) or v <= 0 for v in closes):
        raise IndependentSignalError("Invalid BTC close in candle history.")
    def pct_back(n):
        if len(closes) <= n:
            raise IndependentSignalError("Insufficient lookback candles.")
        return closes[-1] / closes[-1-n] - 1.0
    returns = [math.log(b/a) for a, b in zip(closes[-6:], closes[-5:])]
    mean = sum(returns) / len(returns)
    variance = sum((r-mean)**2 for r in returns) / max(1, len(returns)-1)
    vol = math.sqrt(variance)
    momentum_1m = pct_back(1)
    momentum_3m = pct_back(3)
    momentum_5m = pct_back(5)
    # A dimensionless, bounded directional score. This is not a probability.
    scale = max(vol * math.sqrt(5), 0.00005)
    score = (0.20 * momentum_1m + 0.35 * momentum_3m +
             0.45 * momentum_5m) / scale
    score = max(-5.0, min(5.0, score))
    return {
        "spot_usd": closes[-1],
        "momentum_1m": momentum_1m,
        "momentum_3m": momentum_3m,
        "momentum_5m": momentum_5m,
        "realized_volatility_1m": vol,
        "directional_score": score,
        "feature_asof_utc": datetime.fromtimestamp(candles[-1]["time"], timezone.utc).isoformat(),
        "candle_count": len(candles),
    }


def choose_bias(features, min_score=MIN_EDGE_SCORE):
    score = float(features["directional_score"])
    if score >= min_score:
        return "UP_BIAS"
    if score <= -min_score:
        return "DOWN_BIAS"
    return "NO_CLEAR_BIAS"


def candidate_side(bias):
    """Map directional bias to the KXBTC15M YES/NO label; never authorizes execution."""
    if bias == "UP_BIAS":
        return "yes"
    if bias == "DOWN_BIAS":
        return "no"
    return None


def _get_json(url, timeout=12, max_attempts=4):
    """Fetch JSON with bounded backoff for transient upstream throttling/outages."""
    req = urllib.request.Request(url, headers={
        "Accept": "application/json", "User-Agent": USER_AGENT
    })
    retryable_statuses = {429, 500, 502, 503, 504}
    for attempt in range(max_attempts):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code not in retryable_statuses or attempt + 1 >= max_attempts:
                raise
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            try:
                delay = float(retry_after) if retry_after is not None else 0.0
            except (TypeError, ValueError):
                delay = 0.0
            # Respect a numeric Retry-After but cap waits; otherwise use bounded
            # exponential backoff. Do not spin or flood a rate-limited provider.
            delay = min(20.0, max(delay, 2.0 ** (attempt + 1)))
            time.sleep(delay)
        except (urllib.error.URLError, TimeoutError):
            if attempt + 1 >= max_attempts:
                raise
            time.sleep(min(8.0, 2.0 ** (attempt + 1)))
    raise RuntimeError("Public BTC data request exhausted retry attempts.")


def run_independent_prediction():
    """Read public Coinbase candles and current Kalshi market quotes; no orders."""
    now = time.time()
    candles_payload = _get_json(
        f"{COINBASE}/products/BTC-USD/candles?{urllib.parse.urlencode({'granularity': 60})}"
    )
    candles = parse_coinbase_candles(candles_payload, now=now)
    features = build_features(candles)
    query = urllib.parse.urlencode({"series_ticker": "KXBTC15M", "status": "open", "limit": 100})
    market_payload = _get_json(f"{KALSHI_READ}/markets?{query}")
    candidates = []
    for market in market_payload.get("markets", []):
        try:
            close_time = datetime.fromisoformat(market["close_time"].replace("Z", "+00:00")).timestamp()
            strike = float(market["floor_strike"])
            if close_time > now and strike > 0:
                candidates.append((close_time, strike, market))
        except (KeyError, TypeError, ValueError):
            continue
    if not candidates:
        raise IndependentSignalError("No open KXBTC15M market with a valid future close was found.")
    close_time, strike, market = min(candidates, key=lambda item: item[0])
    book = _get_json(f"{KALSHI_READ}/markets/{urllib.parse.quote(market['ticker'], safe='')}/orderbook")
    ob = book.get("orderbook_fp") or book.get("orderbook") or {}
    def best_bid(key):
        values = ob.get(key) or []
        parsed = []
        for item in values:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                try:
                    price, qty = float(item[0]), float(item[1])
                    if 0 < price < 1 and qty > 0:
                        parsed.append(price)
                except (TypeError, ValueError):
                    continue
        return max(parsed) if parsed else None
    yes_bid = best_bid("yes_dollars") or best_bid("yes")
    no_bid = best_bid("no_dollars") or best_bid("no")
    if yes_bid is None or no_bid is None:
        raise IndependentSignalError("Both Kalshi YES and NO bids are required.")
    yes_ask, no_ask = 1.0-no_bid, 1.0-yes_bid
    if not (0 < yes_ask < 1 and 0 < no_ask < 1 and yes_bid <= yes_ask):
        raise IndependentSignalError("Kalshi order book is crossed or invalid.")
    bias = choose_bias(features)
    return {
        "mode": "INDEPENDENT_SPOT_SIGNAL_READ_ONLY",
        "model_name": "BTC-USD 1m multi-horizon momentum score",
        "data_sources": ["Coinbase Exchange public BTC-USD candles", "Kalshi public KXBTC15M market/orderbook"],
        "market_ticker": market["ticker"],
        "market_title": market.get("title") or market.get("subtitle") or market["ticker"],
        "close_time_utc": datetime.fromtimestamp(close_time, timezone.utc).isoformat(),
        "seconds_left": round(close_time-now, 1),
        "target_price_usd": strike,
        "yes_bid": yes_bid, "yes_ask": yes_ask, "no_bid": no_bid, "no_ask": no_ask,
        "directional_bias": bias,
        "candidate_side": candidate_side(bias),
        "directional_score": round(features["directional_score"], 4),
        "max_position_cost_cents": 50,
        "daily_risk_cap_cents": 200,
        "schedule": "every_15_minutes",
        "features": features,
        "settlement_basis": "NOT THE KALSHI SETTLEMENT BENCHMARK",
        "strategy_validation_status": "NOT_VALIDATED",
        "strategy_validation_holdout_markets": 0,
        "execution_allowed": False,
        "real_orders_sent": False,
        "warning": "Coinbase spot is an independent signal input only. It does not establish the contract's settlement value; this score is not a calibrated probability and is not approved for order execution.",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
    }


if __name__ == "__main__":
    try:
        result = run_independent_prediction()
    except Exception as exc:
        result = {
            "mode": "INDEPENDENT_SPOT_SIGNAL_READ_ONLY",
            "status": "skipped",
            "reason": str(exc)[:250],
            "strategy_validation_status": "NOT_VALIDATED",
            "execution_allowed": False,
            "real_orders_sent": False,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        }
    print(json.dumps(result, indent=2))
