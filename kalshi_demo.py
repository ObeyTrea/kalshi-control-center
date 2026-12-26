"""Isolated Kalshi Demo API adapter. Never falls back to Production credentials or hosts."""
from __future__ import annotations

import base64
import json
from decimal import Decimal
import os
import time
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, ed25519, rsa

DEMO_READ_BASE = "https://external-api-read.demo.kalshi.co/trade-api/v2"
DEMO_TRADE_BASE = "https://external-api.demo.kalshi.co/trade-api/v2"


class DemoConfigError(RuntimeError):
    pass


def load_demo_private_key(pem: str):
    """Parse PEM locally and return only the key object; never log or expose PEM text."""
    try:
        key = serialization.load_pem_private_key(pem.encode("utf-8"), password=None)
    except (TypeError, ValueError):
        raise DemoConfigError("Demo private key is not a valid unencrypted PEM key.") from None
    if isinstance(key, ed25519.Ed25519PrivateKey):
        return key
    if isinstance(key, rsa.RSAPrivateKey):
        if key.key_size < 2048:
            raise DemoConfigError("RSA Demo key must be at least 2048 bits.")
        return key
    raise DemoConfigError("Unsupported Demo key type. Kalshi supports RSA and Ed25519.")


def describe_key_type(key) -> str:
    """Safe, non-secret key metadata for connection diagnostics."""
    if isinstance(key, ed25519.Ed25519PrivateKey):
        return "Ed25519"
    if isinstance(key, rsa.RSAPrivateKey):
        return f"RSA-{key.key_size}"
    return "unsupported"


class KalshiDemoClient:
    """Demo-only signed read client; Production credentials are never consulted."""

    def __init__(self, environ=None, opener=None):
        self.env = environ if environ is not None else os.environ
        self.opener = opener or urllib.request.urlopen

    def _credentials(self):
        key_id = self.env.get("KALSHI_DEMO_API_KEY_ID", "").strip()
        key_path = self.env.get("KALSHI_DEMO_PRIVATE_KEY_PATH", "").strip()
        pem = ""
        if key_path:
            try:
                pem = Path(key_path).read_text(encoding="utf-8").strip()
            except OSError:
                raise DemoConfigError("Demo private-key secret file is not readable at the configured path.") from None
        if not pem:
            pem = self.env.get("KALSHI_DEMO_PRIVATE_KEY", "").replace("\\n", "\n").strip()
        if not key_id or not pem:
            raise DemoConfigError("Demo API Key ID and private key are not configured. Add the key as a Render Secret File or environment value.")
        return key_id, pem

    def detected_key_type(self) -> str:
        _, pem = self._credentials()
        return describe_key_type(load_demo_private_key(pem))

    @staticmethod
    def _sign(pem, timestamp, method, path):
        key = load_demo_private_key(pem)
        message = (timestamp + method + path.split("?", 1)[0]).encode("utf-8")
        if isinstance(key, ed25519.Ed25519PrivateKey):
            signature = key.sign(message)
        else:
            signature = key.sign(
                message,
                padding.PSS(mgf=padding.MGF1(hashes.SHA256()),
                            salt_length=padding.PSS.DIGEST_LENGTH),
                hashes.SHA256(),
            )
        return base64.b64encode(signature).decode("ascii")

    def _request(self, path, authenticated=True, method="GET", payload=None):
        headers = {"Accept": "application/json", "User-Agent": "Kalshi-Control-Center-Demo/1.0"}
        body = None
        if payload is not None:
            body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if authenticated:
            key_id, pem = self._credentials()
            timestamp = str(int(time.time() * 1000))
            signed_path = "/trade-api/v2" + path.split("?", 1)[0]
            headers.update({
                "KALSHI-ACCESS-KEY": key_id,
                "KALSHI-ACCESS-TIMESTAMP": timestamp,
                "KALSHI-ACCESS-SIGNATURE": self._sign(pem, timestamp, method, signed_path),
            })
        base = DEMO_READ_BASE if method == "GET" else DEMO_TRADE_BASE
        req = urllib.request.Request(base + path, data=body, headers=headers, method=method)
        try:
            with self.opener(req, timeout=15) as response:
                raw = response.read().decode("utf-8")
                data = json.loads(raw) if raw else {}
                if not isinstance(data, dict):
                    raise RuntimeError("Unexpected response from Kalshi Demo.")
                return data
        except urllib.error.HTTPError as exc:
            raw_detail = exc.read().decode("utf-8", errors="replace")[:500]
            try:
                error_payload = json.loads(raw_detail) if raw_detail else {}
            except (TypeError, ValueError):
                error_payload = {}
            if isinstance(error_payload, dict):
                detail = error_payload.get("message") or error_payload.get("error") or error_payload.get("error_message") or ""
                if isinstance(detail, dict):
                    detail = detail.get("message") or detail.get("code") or ""
            else:
                detail = ""
            detail = str(detail)[:180]
            for secret_name in ("KALSHI_DEMO_API_KEY_ID", "KALSHI_DEMO_PRIVATE_KEY"):
                secret_value = self.env.get(secret_name, "")
                if secret_value:
                    detail = detail.replace(secret_value, "[REDACTED]")
            suffix = (": " + detail) if detail else ""
            raise RuntimeError("Kalshi Demo returned HTTP " + str(exc.code) + suffix + ".") from None

    def list_orders(self, limit=50):
        query = urllib.parse.urlencode({"limit": min(max(int(limit), 1), 100)})
        return self._request("/portfolio/orders?" + query)

    def create_order(self, ticker, outcome, price_cents, count=1, client_order_id=None):
        if not isinstance(ticker, str) or not ticker.strip() or len(ticker) > 100:
            raise ValueError("A valid market ticker is required.")
        if outcome not in ("yes", "no"):
            raise ValueError("Outcome must be yes or no.")
        if type(price_cents) is not int or not 1 <= price_cents <= 99:
            raise ValueError("Price must be an integer from 1 to 99 cents.")
        if type(count) is not int or not 1 <= count <= 1:
            raise ValueError("Demo test orders are limited to one contract.")
        yes_price = price_cents if outcome == "yes" else 100 - price_cents
        if client_order_id is None:
            client_order_id = __import__("uuid").uuid4().hex
        if not isinstance(client_order_id, str) or not __import__("re").fullmatch(r"[-A-Za-z0-9_:+=/]{1,64}", client_order_id):
            raise ValueError("client_order_id contains unsupported characters or is too long.")
        payload = {
            "ticker": ticker.strip(),
            "client_order_id": client_order_id,
            "side": "bid" if outcome == "yes" else "ask",
            "count": f"{Decimal(count):.2f}",
            "price": f"{Decimal(yes_price) / Decimal(100):.4f}",
            "time_in_force": "immediate_or_cancel",
            "self_trade_prevention_type": "taker_at_cross",
            "post_only": False,
            "cancel_order_on_pause": True,
            "reduce_only": False,
        }
        return self._request("/portfolio/events/orders", authenticated=True, method="POST", payload=payload)

    def get_order(self, order_id):
        """Read one Demo order from the dedicated read host."""
        if not isinstance(order_id, str) or not order_id.strip() or len(order_id) > 128:
            raise ValueError("A valid Demo order ID is required.")
        return self._request("/portfolio/orders/" + urllib.parse.quote(order_id, safe=""))

    def cancel_order(self, order_id, ticker):
        """Cancel a Demo order with the market ticker for shard-aware routing."""
        if not isinstance(order_id, str) or not order_id.strip() or len(order_id) > 128:
            raise ValueError("A valid Demo order ID is required.")
        if not isinstance(ticker, str) or not ticker.strip() or len(ticker) > 128:
            raise ValueError("A valid market ticker is required for cancellation.")
        query = urllib.parse.urlencode({"market_ticker": ticker})
        result = self._request(
            "/portfolio/events/orders/" + urllib.parse.quote(order_id, safe="") + "?" + query,
            authenticated=True, method="DELETE"
        )
        return {
            "order_id": order_id,
            "result": result,
            "note": "Cancellation does not reverse fills already executed; reconcile fill_count and remaining_count.",
        }

    def get_orderbook(self, ticker):
        """Read the Demo orderbook without placing an order."""
        if not isinstance(ticker, str) or not ticker.strip() or len(ticker) > 128:
            raise ValueError("A valid Demo market ticker is required.")
        path = "/markets/" + urllib.parse.quote(ticker, safe="") + "/orderbook"
        return self._request(path, authenticated=False)

    def get_market(self, ticker):
        """Read the public Demo market record, including final settlement result."""
        if not isinstance(ticker, str) or not ticker.strip() or len(ticker) > 128:
            raise ValueError("A valid Demo market ticker is required.")
        return self._request("/markets/" + urllib.parse.quote(ticker, safe=""), authenticated=False)

    def public_markets(self, limit=50, series_ticker=None):
        params = {"limit": min(max(int(limit), 1), 100), "status": "open"}
        if series_ticker:
            params["series_ticker"] = str(series_ticker)
        query = urllib.parse.urlencode(params)
        return self._request("/markets?" + query, authenticated=False).get("markets", [])

    def account_snapshot(self):
        key_type = self.detected_key_type()
        balance = self._request("/portfolio/balance")
        positions = self._request("/portfolio/positions?count_filter=position")
        return {
            "configured": True,
            "authenticated": True,
            "environment": "demo",
            "key_type": key_type,
            "balance": balance,
            "positions": positions.get("market_positions", positions.get("positions", [])),
            "message": f"Kalshi Demo authentication is working ({key_type}). This connection is isolated from Production.",
        }


def demo_status(environ=None):
    env = environ if environ is not None else os.environ
    key_path = env.get("KALSHI_DEMO_PRIVATE_KEY_PATH", "").strip()
    configured = bool(env.get("KALSHI_DEMO_API_KEY_ID", "").strip() and
                      (key_path or env.get("KALSHI_DEMO_PRIVATE_KEY", "").strip()))
    if not configured:
        return {
            "configured": False, "authenticated": False, "environment": "demo",
            "key_type": None,
            "message": "Add the separate Demo API Key ID and private key to Render. Production keys are not accepted here.",
        }
    client = KalshiDemoClient(env)
    try:
        key_type = client.detected_key_type()
        result = client.account_snapshot()
        result["key_type"] = key_type
        return result
    except Exception as exc:
        print("kalshi_demo_auth_error", type(exc).__name__)
        return {
            "configured": True, "authenticated": False, "environment": "demo",
            "key_type": locals().get("key_type"),
            "message": str(exc) if isinstance(exc, DemoConfigError) else "Demo authentication failed. Verify the Demo key pair and its read permissions.",
        }
