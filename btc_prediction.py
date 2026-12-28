"""Read-only BTC 15-minute prediction using the official CF-BRTI feed.

The normal approximation is exploratory, not a trained/validated strategy.
The Demo order gate separately requires a PASS from btc_model.py on real,
point-in-time CF-BRTI history; this module never fabricates that status.
"""
import json
import math
import statistics
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from cf_brti import BRTIDataError, KalshiBRTIClient

KALSHI_READ = "https://external-api-read.kalshi.com/trade-api/v2"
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


def _best_level(values):
    """Return best bid price and executable displayed quantity."""
    parsed = []
    for item in values or []:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            try:
                price, quantity = float(item[0]), float(item[1])
                if math.isfinite(price) and math.isfinite(quantity) and 0 < price < 1 and quantity > 0:
                    parsed.append((price, quantity))
            except (TypeError, ValueError):
                continue
    if not parsed:
        return None, 0
    best_price = max(price for price, _ in parsed)
    depth = sum(quantity for price, quantity in parsed if price == best_price)
    return best_price, int(math.floor(depth))


def _best(values):
    return _best_level(values)[0]


def executable_orderbook_quotes(orderbook):
    """Return executable asks when available; preserve one-sided books as unexecutable."""
    yes_bid, yes_bid_depth = _best_level(orderbook.get("yes_dollars") or orderbook.get("yes"))
    no_bid, no_bid_depth = _best_level(orderbook.get("no_dollars") or orderbook.get("no"))
    yes_ask = 1.0 - no_bid if no_bid is not None else None
    no_ask = 1.0 - yes_bid if yes_bid is not None else None
    if yes_ask is not None and no_ask is not None:
        if not (0 < yes_bid < 1 and 0 < no_bid < 1
                and 0 < yes_ask < 1 and 0 < no_ask < 1
                and yes_bid <= yes_ask):
            raise PredictionDataError("Kalshi order book is crossed or has invalid prices.")
        executable = True
        reason = None
    else:
        executable = False
        reason = "One-sided Kalshi order book; executable asks cannot be calculated."
    return {
        "yes_bid": yes_bid, "no_bid": no_bid,
        "yes_ask": yes_ask, "no_ask": no_ask,
        "yes_ask_depth": no_bid_depth, "no_ask_depth": yes_bid_depth,
        "yes_bid_depth": yes_bid_depth, "no_bid_depth": no_bid_depth,
        "executable": executable, "reason": reason,
    }


def fair_yes_probability(spot, target, seconds_left, sigma_per_sqrt_second):
    """Exploratory normal approximation; not a calibrated probability."""
    if seconds_left <= 0 or sigma_per_sqrt_second <= 0:
        raise ValueError("Positive time remaining and volatility are required.")
    horizon = max(seconds_left - 40.0, 1.0)
    sd = sigma_per_sqrt_second * math.sqrt(horizon)
    z = (spot - target) / sd
    return max(0.0, min(1.0, 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))))



def signal_strength_score(edge):
    """Map a nonzero absolute probability gap to a 1-999 research score.

    This is a ranking scale, not a percentage, confidence probability, or
    claim of expected return. Zero edge maps to zero (no directional signal).
    """
    if edge is None:
        return 0
    value = float(edge)
    if not math.isfinite(value):
        return 0
    if value == 0:
        return 0
    return max(1, min(999, int(round(abs(value) * 999))))


def candidate_side_from_edge(edge):
    """Return a directional paper candidate for any nonzero 1-999 score."""
    if edge is None:
        return None
    value = float(edge)
    if not math.isfinite(value) or value == 0:
        return None
    return "yes" if value > 0 else "no"

def _get_current_market(now=None):
    now = time.time() if now is None else now
    query = urllib.parse.urlencode({
        "series_ticker": "KXBTC15M", "status": "open", "limit": 100
    })
    payload = _get_json(f"{KALSHI_READ}/markets?{query}")
    candidates = []
    for market in payload.get("markets", []):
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


def brti_features(ticks, target):
    """Build causal short-horizon features from timestamped BRTI ticks."""
    if len(ticks) < 60:
        raise PredictionDataError("At least 60 fresh CF-BRTI observations are required.")
    end_ms = ticks[-1]["time_ms"]
    values = [row["value"] for row in ticks]
    times = [row["time_ms"] for row in ticks]
    spot = values[-1]

    def prior_value(seconds):
        cutoff = end_ms - seconds * 1000
        eligible = [i for i, stamp in enumerate(times) if stamp <= cutoff]
        if not eligible:
            raise PredictionDataError(f"Insufficient BRTI history for {seconds}-second feature.")
        return values[eligible[-1]]

    p60, p180, p300 = prior_value(60), prior_value(180), prior_value(300)
    recent = [(v2-v1) for v1, v2 in zip(values[-301:], values[-300:])]
    if len(recent) < 30:
        raise PredictionDataError("Insufficient BRTI returns to estimate volatility.")
    sigma = statistics.stdev(recent)
    if not math.isfinite(sigma) or sigma <= 0:
        raise PredictionDataError("CF-BRTI volatility estimate is invalid.")
    return {
        "spot": spot,
        "sigma_per_sqrt_second": sigma,
        "ret_1m": (spot / p60) - 1.0,
        "ret_3m": (spot / p180) - 1.0,
        "ret_5m": (spot / p300) - 1.0,
        "vol_5m": sigma,
        "spot_vs_open_bps": ((spot / target) - 1.0) * 10000.0,
        "feature_asof_utc": datetime.fromtimestamp(end_ms / 1000, timezone.utc).isoformat(),
    }


def run_prediction(brti_client=None):
    now = time.time()
    market, close_ts, target = _get_current_market(now)
    seconds_left = close_ts - now
    if seconds_left <= 60:
        raise PredictionDataError("Current 15-minute window is in its final minute; prediction skipped.")
    try:
        ticks = (brti_client or KalshiBRTIClient()).latest_values()
    except BRTIDataError as exc:
        raise PredictionDataError(str(exc)) from None
    features = brti_features(ticks, target)
    spot, sigma = features["spot"], features["sigma_per_sqrt_second"]
    if time.time() - ticks[-1]["time_ms"] / 1000 > 15:
        raise PredictionDataError("CF-BRTI feed became stale during prediction; skipped.")

    book = _get_json(f"{KALSHI_READ}/markets/{urllib.parse.quote(market['ticker'], safe='')}/orderbook")
    orderbook = book.get("orderbook_fp") or book.get("orderbook") or {}
    quote_observed_at_utc = datetime.now(timezone.utc).isoformat()
    quotes = executable_orderbook_quotes(orderbook)
    yes_bid, no_bid = quotes["yes_bid"], quotes["no_bid"]
    yes_ask, no_ask = quotes["yes_ask"], quotes["no_ask"]

    fair = fair_yes_probability(spot, target, seconds_left, sigma)
    if quotes["executable"]:
        midpoint = (yes_bid + yes_ask) / 2.0
        edge = fair - midpoint
        direction = "UP EDGE" if edge >= 0.03 else "DOWN EDGE" if edge <= -0.03 else "NO CLEAR EDGE"
        candidate_side = candidate_side_from_edge(edge)
        prediction_status = "PREDICTION_AVAILABLE"
        no_trade_reason = None
    else:
        midpoint = None
        edge = None
        direction = "UNEXECUTABLE ORDERBOOK"
        candidate_side = None
        prediction_status = "UNEXECUTABLE_ORDERBOOK"
        no_trade_reason = quotes["reason"]
    return {
        "mode": "READ_ONLY_BRTI_PREDICTION_TEST",
        "status": prediction_status,
        "execution_allowed": False,
        "no_trade_reason": no_trade_reason,
        "real_orders_sent": False,
        "series_ticker": "KXBTC15M",
        "market_ticker": market["ticker"],
        "market_title": market.get("title") or market.get("subtitle") or "BTC price up in next 15 mins?",
        "close_time_utc": datetime.fromtimestamp(close_ts, timezone.utc).isoformat(),
        "quote_observed_at_utc": quote_observed_at_utc,
        "seconds_left": round(seconds_left, 1),
        "target_price_usd": round(target, 2),
        "brti_spot_usd": round(spot, 2),
        "yes_bid": round(yes_bid, 4) if yes_bid is not None else None,
        "no_bid": round(no_bid, 4) if no_bid is not None else None,
        "yes_ask": round(yes_ask, 4) if yes_ask is not None else None,
        "no_ask": round(no_ask, 4) if no_ask is not None else None,
        "yes_ask_depth": quotes["yes_ask_depth"],
        "no_ask_depth": quotes["no_ask_depth"],
        "quote_snapshot_source": "KALSHI_PUBLIC_ORDERBOOK",
        "quote_snapshot_observed_at_utc": quote_observed_at_utc,
        "market_midpoint_probability": round(midpoint, 4) if midpoint is not None else None,
        "model_yes_probability": round(fair, 4),
        "model_minus_market": round(edge, 4) if edge is not None else None,
        "signal_strength_score": signal_strength_score(edge),
        "signal_strength_scale": "1-999; absolute probability gap scaled linearly; not a percentage or calibrated confidence",
        "direction": direction,
        # One-sided books are saved for research but are never trade candidates.
        "candidate_side": candidate_side,
        "volatility_usd_per_sqrt_second": round(sigma, 6),
        "features": features,
        "settlement_data_source": "CF_BRTI",
        "data_sources": ["Kalshi public market/orderbook API", "Kalshi-authenticated CF Benchmarks BRTI values"],
        "strategy_validation_status": "NOT_VALIDATED",
        "strategy_validation_holdout_markets": 0,
        "settlement_basis_warning": "BRTI is the official index feed; this snapshot's target approximation and normal model still require contract-level historical validation.",
        "model_warning": "Live BRTI feed integration is active, but the statistical model is exploratory and has not passed the required 500+ holdout-market test. Automated order routing must skip.",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
    }


if __name__ == "__main__":
    try:
        result = run_prediction()
    except PredictionDataError as exc:
        result = {
            "mode": "READ_ONLY_BRTI_PREDICTION_TEST",
            "status": "skipped",
            "reason": str(exc),
            "real_orders_sent": False,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        }
    print(json.dumps(result, indent=2))
