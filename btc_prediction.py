"""Read-only BTC 15-minute prediction snapshot for Kalshi.

Uses Kalshi's public KXBTC15M market/order book and Coinbase BTC-USD spot
candles as a transparent proxy for the CF Benchmarks settlement index.
Never places orders. The proxy mismatch is reported in every result.
"""
import json
import math
import statistics
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

KALSHI_READ = "https://external-api-read.kalshi.com/trade-api/v2"
COINBASE = "https://api.exchange.coinbase.com"
USER_AGENT = "Kalshi-Control-Center/1.0"


class PredictionDataError(RuntimeError):
    pass


def _get_json(url, timeout=12):
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": USER_AGENT}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _parse_time(value):
    if not value:
        raise PredictionDataError("Market close_time is missing.")
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def _best(values):
    parsed = []
    for item in values or []:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            try:
                if float(item[1]) > 0:
                    parsed.append(float(item[0]))
            except (TypeError, ValueError):
                continue
    return max(parsed) if parsed else None


def fair_yes_probability(spot, target, seconds_left, sigma_per_sqrt_second):
    """Normal approximation to the 15m YES outcome; a model estimate, not truth."""
    if seconds_left <= 0 or sigma_per_sqrt_second <= 0:
        raise ValueError("Positive time remaining and volatility are required.")
    horizon = max(seconds_left - 40.0, 1.0)
    sd = sigma_per_sqrt_second * math.sqrt(horizon)
    z = (spot - target) / sd
    return max(0.0, min(1.0, 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))))


def _get_current_market(now=None):
    now = time.time() if now is None else now
    query = urllib.parse.urlencode({
        "series_ticker": "KXBTC15M", "status": "open", "limit": 100
    })
    payload = _get_json(f"{KALSHI_READ}/markets?{query}")
    markets = payload.get("markets", [])
    candidates = []
    for market in markets:
        try:
            close_ts = _parse_time(market.get("close_time"))
            target = float(market.get("floor_strike"))
            if close_ts > now and market.get("ticker"):
                candidates.append((close_ts, target, market))
        except (TypeError, ValueError, PredictionDataError):
            continue
    if not candidates:
        raise PredictionDataError("No open KXBTC15M market with a future close and target was returned.")
    close_ts, target, market = min(candidates, key=lambda row: row[0])
    return market, close_ts, target


def _coinbase_spot_and_volatility():
    ticker = _get_json(f"{COINBASE}/products/BTC-USD/ticker")
    spot = float(ticker["price"])
    candles = _get_json(f"{COINBASE}/products/BTC-USD/candles?granularity=60")
    closes = [float(row[4]) for row in sorted(candles, key=lambda row: row[0])[-61:]]
    changes = [b - a for a, b in zip(closes, closes[1:])]
    if len(changes) < 20:
        raise PredictionDataError("Not enough one-minute BTC candles to estimate volatility.")
    sigma = statistics.stdev(changes) / math.sqrt(60.0)
    if not math.isfinite(sigma) or sigma <= 0:
        raise PredictionDataError("BTC volatility estimate is invalid.")
    return spot, sigma


def run_prediction():
    now = time.time()
    market, close_ts, target = _get_current_market(now)
    spot, sigma = _coinbase_spot_and_volatility()
    seconds_left = close_ts - now
    if seconds_left <= 60:
        raise PredictionDataError("Current 15-minute window is in its final minute; prediction skipped.")
    book = _get_json(f"{KALSHI_READ}/markets/{urllib.parse.quote(market['ticker'], safe='')}/orderbook")
    orderbook = book.get("orderbook_fp") or book.get("orderbook") or {}
    yes_bid = _best(orderbook.get("yes_dollars") or orderbook.get("yes"))
    no_bid = _best(orderbook.get("no_dollars") or orderbook.get("no"))
    if yes_bid is None or no_bid is None:
        raise PredictionDataError("Both YES and NO bids are required to calculate an executable midpoint.")
    yes_ask = 1.0 - no_bid
    if not (0 < yes_bid < 1 and 0 < yes_ask < 1 and yes_bid <= yes_ask):
        raise PredictionDataError("Kalshi order book is crossed or has invalid prices.")
    fair = fair_yes_probability(spot, target, seconds_left, sigma)
    midpoint = (yes_bid + yes_ask) / 2.0
    edge = fair - midpoint
    # Require a 3 percentage-point model/market gap before labeling an edge.
    # This is a conservative research threshold, not a validated profitability claim.
    if edge >= 0.03:
        direction = "UP EDGE"
    elif edge <= -0.03:
        direction = "DOWN EDGE"
    else:
        direction = "NO CLEAR EDGE"
    return {
        "mode": "READ_ONLY_PREDICTION_TEST",
        "real_orders_sent": False,
        "series_ticker": "KXBTC15M",
        "market_ticker": market["ticker"],
        "market_title": market.get("title") or market.get("subtitle") or "BTC price up in next 15 mins?",
        "close_time_utc": datetime.fromtimestamp(close_ts, timezone.utc).isoformat(),
        "seconds_left": round(seconds_left, 1),
        "target_price_usd": round(target, 2),
        "coinbase_spot_usd": round(spot, 2),
        "yes_bid": round(yes_bid, 4),
        "yes_ask": round(yes_ask, 4),
        "market_midpoint_probability": round(midpoint, 4),
        "model_yes_probability": round(fair, 4),
        "model_minus_market": round(edge, 4),
        "direction": direction,
        "volatility_usd_per_sqrt_second": round(sigma, 6),
        "data_sources": ["Kalshi public market/orderbook API", "Coinbase BTC-USD ticker and 1-minute candles"],
        "settlement_basis_warning": "Kalshi settles against CF Benchmarks BRTI, not Coinbase spot. Coinbase is only a proxy; this estimate is not settlement-grade.",
        "model_warning": "Exploratory normal-distribution model, not validated or backtested. No order recommendation and no orders submitted.",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
    }


if __name__ == "__main__":
    try:
        result = run_prediction()
    except PredictionDataError as exc:
        # A scheduled snapshot can legitimately land in the final minute of a
        # 15-minute contract. Report a structured skip instead of failing the
        # entire hourly monitor; all other data errors remain visible failures.
        if "final minute; prediction skipped" not in str(exc):
            raise
        result = {
            "mode": "READ_ONLY_PREDICTION_TEST",
            "status": "skipped",
            "reason": str(exc),
            "real_orders_sent": False,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        }
    print(json.dumps(result, indent=2))
