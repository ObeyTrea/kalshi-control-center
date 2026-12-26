"""Fail-closed Kalshi Production order client.

The authenticated app exposes manual production order-create, read, and cancel
routes through this client. There is no automatic BTC signal-to-live-order
scheduler: the independent Coinbase signal remains research-only and cannot
authorize execution. Real orders require all explicit production risk gates.
"""
from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
import time
import uuid
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from btc_model import fee_cents as _fee_cents_per_contract
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, ed25519, rsa


PRODUCTION_READ_BASE = "https://external-api-read.kalshi.com/trade-api/v2"
PRODUCTION_TRADE_BASE = "https://external-api.kalshi.com/trade-api/v2"
ORDER_PATH = "/trade-api/v2/portfolio/events/orders"
MAX_ORDER_CENTS = 50
MAX_DAILY_RISK_CENTS = 200
# Until fills/positions are reconciled, never recycle reserved risk across days.
MAX_LIFETIME_COMMITTED_CENTS = 200


class LiveTradingDisabled(RuntimeError):
    pass


class RiskLimitError(ValueError):
    pass


class KalshiAPIError(RuntimeError):
    pass


def _decimal(value: Any, field: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f"{field} must be a valid decimal") from None
    if not result.is_finite():
        raise ValueError(f"{field} must be finite")
    return result


class DailyRiskLedger:
    """SQLite for local tests; PostgreSQL for durable live risk state."""

    def __init__(self, path: str):
        if not path:
            raise ValueError("LIVE_RISK_DB must point to persistent storage")
        self._postgres = None
        if path.startswith(("postgres://", "postgresql://")):
            from durable_risk_ledger import PostgresDailyRiskLedger
            self._postgres = PostgresDailyRiskLedger(path)
            self.path = None
            return
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS live_risk (
                    day TEXT NOT NULL,
                    client_order_id TEXT PRIMARY KEY,
                    ticker TEXT NOT NULL,
                    committed_cents INTEGER NOT NULL,
                    created_at INTEGER NOT NULL
                )
            """)

    def _connect(self):
        return sqlite3.connect(str(self.path), timeout=10)

    def committed_today(self) -> int:
        if self._postgres is not None:
            return self._postgres.committed_today()
        day = time.strftime("%Y-%m-%d", time.gmtime())
        with self._connect() as db:
            row = db.execute(
                "SELECT COALESCE(SUM(committed_cents), 0) FROM live_risk WHERE day=?",
                (day,),
            ).fetchone()
        return int(row[0])

    def reserve(self, client_order_id: str, ticker: str, cents: int, daily_cap: int) -> None:
        if self._postgres is not None:
            return self._postgres.reserve(client_order_id, ticker, cents, daily_cap)
        day = time.strftime("%Y-%m-%d", time.gmtime())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT COALESCE(SUM(committed_cents), 0) FROM live_risk WHERE day=?",
                (day,),
            ).fetchone()
            used_today = int(row[0])
            lifetime_row = db.execute(
                "SELECT COALESCE(SUM(committed_cents), 0) FROM live_risk"
            ).fetchone()
            used_lifetime = int(lifetime_row[0])
            if used_today + cents > daily_cap:
                raise RiskLimitError(
                    f"Daily committed-risk cap would be exceeded ({used_today}+{cents}>{daily_cap} cents)"
                )
            if used_lifetime + cents > MAX_LIFETIME_COMMITTED_CENTS:
                raise RiskLimitError(
                    "Conservative lifetime exposure reserve is exhausted; reconcile and review "
                    "all prior orders before increasing this limit."
                )
            db.execute(
                "INSERT INTO live_risk(day, client_order_id, ticker, committed_cents, created_at) "
                "VALUES(?,?,?,?,?)",
                (day, client_order_id, ticker, cents, int(time.time())),
            )

    def reconciliation_candidates(self, limit: int = 100) -> list[dict]:
        if self._postgres is not None:
            return self._postgres.reconciliation_candidates(limit)
        return []

    def mark_outcome(self, client_order_id: str, state: str, exchange_order_id: str | None = None,
                     filled_count: str = "0", remaining_count: str | None = None,
                     response_json: dict | None = None) -> None:
        if self._postgres is not None:
            return self._postgres.mark_outcome(
                client_order_id, state, exchange_order_id, filled_count,
                remaining_count, response_json
            )
        # SQLite is only used by unit tests/local paper diagnostics. Production
        # requires PostgreSQL, where outcomes are persisted by the durable ledger.
        return None

def _risk_cost_breakdown(qty, price_cents, slippage_cents=1):
    """Conservatively reserve principal, taker fee, and slippage in cents."""
    principal = int((qty * Decimal(price_cents)).to_integral_value(rounding=ROUND_CEILING))
    fee_per_contract = _fee_cents_per_contract(price_cents / 100.0)
    fees = int((qty * Decimal(fee_per_contract)).to_integral_value(rounding=ROUND_CEILING))
    slippage = int((qty * Decimal(slippage_cents)).to_integral_value(rounding=ROUND_CEILING))
    return {
        "principal_cents": principal,
        "estimated_fee_cents": fees,
        "estimated_slippage_cents": slippage,
        "all_in_cents": principal + fees + slippage,
    }


class KalshiLiveOrderClient:
    def __init__(self, environ: dict[str, str] | None = None, opener=None):
        self.env = environ if environ is not None else os.environ
        self.opener = opener or urlopen

    def _config(self):
        if self.env.get("LIVE_TRADING_ENABLED") != "1":
            raise LiveTradingDisabled("Live order placement is disabled.")
        if self.env.get("KALSHI_ENV") != "production":
            raise LiveTradingDisabled("KALSHI_ENV must be production for live orders.")
        if self.env.get("LIVE_RISK_ACK") != "I_ACCEPT_LIVE_RISK_LIMITS":
            raise LiveTradingDisabled("Explicit live-risk acknowledgement is missing.")
        # Independent kill switch: live execution stays blocked unless an operator
        # explicitly sets this to OFF after verifying all safety prerequisites.
        if self.env.get("LIVE_EMERGENCY_STOP", "ON").strip().upper() != "OFF":
            raise LiveTradingDisabled("Emergency stop is active; live order placement is blocked.")
        key_id = self.env.get("KALSHI_API_KEY_ID", "").strip()
        # Match the dashboard's secure Render Secret File configuration.
        # Never log or return PEM contents.
        key_path = self.env.get("KALSHI_PRIVATE_KEY_PATH", "").strip()
        private_pem = ""
        if key_path:
            try:
                private_pem = Path(key_path).read_text(encoding="utf-8").strip()
            except OSError:
                raise LiveTradingDisabled("Production private-key Secret File is not readable.") from None
        if not private_pem:
            private_pem = self.env.get("KALSHI_PRIVATE_KEY", "").replace("\\n", "\n").strip()
        if not key_id or not private_pem:
            raise LiveTradingDisabled("Production Kalshi API credentials are not configured.")
        try:
            max_trade = int(self.env.get("LIVE_MAX_TRADE_CENTS", ""))
            daily_cap = int(self.env.get("LIVE_DAILY_RISK_CAP_CENTS", ""))
        except ValueError:
            raise LiveTradingDisabled("Explicit numeric live risk limits are required.") from None
        if max_trade != MAX_ORDER_CENTS or daily_cap != MAX_DAILY_RISK_CENTS:
            raise LiveTradingDisabled("Live risk limits must be exactly 50 cents per order and 200 cents daily.")
        db_path = self.env.get("LIVE_RISK_DB", "").strip()
        if not db_path.startswith(("postgres://", "postgresql://")):
            raise LiveTradingDisabled(
                "A managed PostgreSQL LIVE_RISK_DB URL is required; local Render filesystem storage is not durable."
            )
        return key_id, private_pem, db_path, max_trade, daily_cap

    @staticmethod
    def _signature(private_pem: str, timestamp: str, method: str, path: str) -> str:
        key = serialization.load_pem_private_key(private_pem.encode("utf-8"), password=None)
        message = f"{timestamp}{method}{path.split('?', 1)[0]}".encode("utf-8")
        if isinstance(key, ed25519.Ed25519PrivateKey):
            signature = key.sign(message)
        elif isinstance(key, rsa.RSAPrivateKey):
            signature = key.sign(
                message,
                padding.PSS(mgf=padding.MGF1(hashes.SHA256()),
                            salt_length=padding.PSS.DIGEST_LENGTH),
                hashes.SHA256(),
            )
        else:
            raise ValueError("Unsupported Kalshi key type; use RSA or Ed25519.")
        return base64.b64encode(signature).decode("ascii")

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        key_id, pem, _, _, _ = self._config()
        timestamp = str(int(time.time() * 1000))
        signature = self._signature(pem, timestamp, method, path)
        payload = None if body is None else json.dumps(body, separators=(",", ":")).encode()
        base_url = PRODUCTION_READ_BASE if method.upper() == "GET" else PRODUCTION_TRADE_BASE
        req = Request(
            base_url + path.removeprefix("/trade-api/v2"),
            data=payload,
            method=method,
            headers={
                "Content-Type": "application/json",
                "KALSHI-ACCESS-KEY": key_id,
                "KALSHI-ACCESS-TIMESTAMP": timestamp,
                "KALSHI-ACCESS-SIGNATURE": signature,
            },
        )
        try:
            with self.opener(req, timeout=15) as response:
                raw = response.read().decode("utf-8")
                data = json.loads(raw) if raw else {}
                if not isinstance(data, dict):
                    raise KalshiAPIError("Unexpected Kalshi response shape.")
                return data
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:1000]
            raise KalshiAPIError(f"Kalshi HTTP {exc.code}: {detail}") from None
        except (URLError, TimeoutError, OSError) as exc:
            # Never retry a timed-out create automatically: the order may have landed.
            raise KalshiAPIError(
                f"Order request outcome is unknown ({type(exc).__name__}); reconcile before retrying."
            ) from None

    def place_yes_bid(self, ticker: str, price_cents: int, count: str | int | Decimal = "1.00",
                      client_order_id: str | None = None) -> dict:
        """Place a bounded, immediate-or-cancel YES bid on a BTC 15-minute market."""
        key_id, pem, db_path, max_trade, daily_cap = self._config()
        del key_id, pem
        if not isinstance(ticker, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{3,128}", ticker):
            raise ValueError("Invalid market ticker.")
        if "BTC" not in ticker.upper() or not ("15M" in ticker.upper() or "15-MIN" in ticker.upper()):
            raise ValueError("This executor is restricted to BTC 15-minute market tickers.")
        if isinstance(price_cents, bool) or not isinstance(price_cents, int) or not 1 <= price_cents <= 99:
            raise ValueError("price_cents must be an integer from 1 to 99.")
        qty = _decimal(count, "count")
        if qty <= 0 or qty > 50 or qty != qty.quantize(Decimal("0.01")):
            raise ValueError("count must be greater than 0 and no more than 50, in 0.01 increments.")
        # Reserve principal + taker fee + 1-cent slippage per contract.
        risk = _risk_cost_breakdown(qty, price_cents)
        cost_cents = risk["all_in_cents"]
        if cost_cents <= 0 or cost_cents > max_trade:
            raise RiskLimitError(f"All-in order cost {cost_cents} cents exceeds the 50-cent per-order cap.")
        order_id = client_order_id or str(uuid.uuid4())
        if not re.fullmatch(r"[A-Za-z0-9_\-:+=/]{1,64}", order_id):
            raise ValueError("client_order_id contains unsupported characters or is too long.")

        # Reserve before sending. A timeout remains reserved until manually reconciled.
        ledger = DailyRiskLedger(db_path)
        ledger.reserve(order_id, ticker, cost_cents, daily_cap)
        body = {
            "ticker": ticker,
            "client_order_id": order_id,
            "side": "bid",
            "count": format(qty, ".2f"),
            "price": f"{Decimal(price_cents) / Decimal(100):.4f}",
            "time_in_force": "immediate_or_cancel",
            "self_trade_prevention_type": "taker_at_cross",
            "post_only": False,
            "cancel_order_on_pause": True,
            "reduce_only": False,
        }
        try:
            result = self._request("POST", ORDER_PATH, body)
        except Exception as exc:
            # Persist an explicit unknown outcome when possible. The reservation
            # remains charged even if this update fails, so no automatic retry occurs.
            try:
                mark_outcome = getattr(ledger, "mark_outcome", None)
                if mark_outcome:
                    mark_outcome(order_id, "unknown", response_json={"error_type": type(exc).__name__})
            except Exception:
                pass
            raise
        if not result.get("order_id"):
            try:
                mark_outcome = getattr(ledger, "mark_outcome", None)
                if mark_outcome:
                    mark_outcome(order_id, "unknown", response_json={"response": result})
            except Exception:
                pass
            raise KalshiAPIError("Kalshi did not return an order_id; reconcile account orders.")
        # HTTP success is acceptance only; persist the exchange ID and fill state.
        # A failure to persist this update is surfaced, while the original risk
        # reservation remains in place for manual recovery.
        mark_outcome = getattr(ledger, "mark_outcome", None)
        if mark_outcome:
            mark_outcome(
                order_id, "accepted", exchange_order_id=str(result["order_id"]),
                filled_count=str(result.get("fill_count", "0")),
                remaining_count=str(result.get("remaining_count", "")) or None,
                response_json=result,
            )
        return {
            "order_id": result["order_id"],
            "client_order_id": result.get("client_order_id", order_id),
            "fill_count": result.get("fill_count", "unknown"),
            "remaining_count": result.get("remaining_count", "unknown"),
            "average_fill_price": result.get("average_fill_price"),
            "average_fee_paid": result.get("average_fee_paid"),
            "reserved_risk_cents": cost_cents,
            "estimated_fee_cents": risk["estimated_fee_cents"],
            "estimated_slippage_cents": risk["estimated_slippage_cents"],
            "accepted": True,
            "note": "Accepted is not the same as filled; reconcile fills and remaining_count.",
        }


    def place_no_bid(self, ticker: str, price_cents: int, count: str | int | Decimal = "1.00",
                     client_order_id: str | None = None) -> dict:
        """Buy NO with a bounded YES-book ask; price_cents is the NO cost in cents."""
        _, _, db_path, max_trade, daily_cap = self._config()
        if not isinstance(ticker, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{3,128}", ticker):
            raise ValueError("Invalid market ticker.")
        if "BTC" not in ticker.upper() or not ("15M" in ticker.upper() or "15-MIN" in ticker.upper()):
            raise ValueError("This executor is restricted to BTC 15-minute market tickers.")
        if isinstance(price_cents, bool) or not isinstance(price_cents, int) or not 1 <= price_cents <= 99:
            raise ValueError("price_cents must be an integer from 1 to 99.")
        qty = _decimal(count, "count")
        if qty <= 0 or qty > 50 or qty != qty.quantize(Decimal("0.01")):
            raise ValueError("count must be greater than 0 and no more than 50, in 0.01 increments.")
        risk = _risk_cost_breakdown(qty, price_cents)
        cost_cents = risk["all_in_cents"]
        if cost_cents <= 0 or cost_cents > max_trade:
            raise RiskLimitError(f"All-in order cost {cost_cents} cents exceeds the 50-cent per-order cap.")
        order_id = client_order_id or str(uuid.uuid4())
        if not re.fullmatch(r"[-A-Za-z0-9_:+=/]{1,64}", order_id):
            raise ValueError("client_order_id contains unsupported characters or is too long.")
        ledger = DailyRiskLedger(db_path)
        ledger.reserve(order_id, ticker, cost_cents, daily_cap)
        body = {
            "ticker": ticker,
            "client_order_id": order_id,
            "side": "ask",
            "count": format(qty, ".2f"),
            "price": f"{Decimal(100 - price_cents) / Decimal(100):.4f}",
            "time_in_force": "immediate_or_cancel",
            "self_trade_prevention_type": "taker_at_cross",
            "post_only": False,
            "cancel_order_on_pause": True,
            "reduce_only": False,
        }
        try:
            result = self._request("POST", ORDER_PATH, body)
        except Exception as exc:
            try:
                ledger.mark_outcome(order_id, "unknown", response_json={"error_type": type(exc).__name__})
            except Exception:
                pass
            raise
        if not result.get("order_id"):
            try:
                ledger.mark_outcome(order_id, "unknown", response_json={"response": result})
            except Exception:
                pass
            raise KalshiAPIError("Kalshi did not return an order_id; reconcile account orders.")
        ledger.mark_outcome(
            order_id, "accepted", exchange_order_id=str(result["order_id"]),
            filled_count=str(result.get("fill_count", "0")),
            remaining_count=str(result.get("remaining_count", "")) or None,
            response_json=result,
        )
        return {
            "order_id": result["order_id"],
            "client_order_id": result.get("client_order_id", order_id),
            "outcome": "no",
            "fill_count": result.get("fill_count", "unknown"),
            "remaining_count": result.get("remaining_count", "unknown"),
            "reserved_risk_cents": cost_cents,
            "estimated_fee_cents": risk["estimated_fee_cents"],
            "estimated_slippage_cents": risk["estimated_slippage_cents"],
            "accepted": True,
            "note": "Accepted is not the same as filled; reconcile fills and remaining_count.",
        }

    def get_order(self, order_id: str) -> dict:
        """Fetch one order for reconciliation; never assumes acceptance means a fill."""
        self._config()
        if not isinstance(order_id, str) or not re.fullmatch(r"[A-Za-z0-9-]{8,64}", order_id):
            raise ValueError("Invalid Kalshi order ID.")
        return self._request("GET", f"/trade-api/v2/portfolio/orders/{order_id}")

    def cancel_order(self, order_id: str, ticker: str) -> dict:
        """Cancel an order by ID, routing to its exchange shard using the market ticker."""
        self._config()
        if not isinstance(order_id, str) or not re.fullmatch(r"[A-Za-z0-9-]{8,64}", order_id):
            raise ValueError("Invalid Kalshi order ID.")
        if not isinstance(ticker, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{3,128}", ticker):
            raise ValueError("A valid market ticker is required for shard-aware cancellation.")
        result = self._request("DELETE", f"/trade-api/v2/portfolio/events/orders/{order_id}?market_ticker={ticker}")
        return {
            "order_id": order_id,
            "cancel_response": result,
            "note": "Cancellation does not reverse fills already executed; reconcile fills and remaining quantity.",
        }
