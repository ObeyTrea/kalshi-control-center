"""Isolated Kalshi Demo API adapter. Never falls back to Production credentials or hosts."""
from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, ed25519, rsa

DEMO_READ_BASE = "https://external-api-read.demo.kalshi.co/trade-api/v2"
DEMO_TRADE_BASE = "https://external-api.demo.kalshi.co/trade-api/v2"


class DemoConfigError(RuntimeError):
    pass


class KalshiDemoClient:
    """Demo-only signed read client; Production credentials are never consulted."""

    def __init__(self, environ=None, opener=None):
        self.env = environ if environ is not None else os.environ
        self.opener = opener or urllib.request.urlopen

    def _credentials(self):
        key_id = self.env.get("KALSHI_DEMO_API_KEY_ID", "").strip()
        pem = self.env.get("KALSHI_DEMO_PRIVATE_KEY", "").replace("\\n", "\n").strip()
        if not key_id or not pem:
            raise DemoConfigError("Demo API credentials are not configured in Render.")
        return key_id, pem

    @staticmethod
    def _sign(pem, timestamp, method, path):
        key = serialization.load_pem_private_key(pem.encode("utf-8"), password=None)
        message = (timestamp + method + path.split("?", 1)[0]).encode("utf-8")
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
            raise ValueError("Unsupported API key type; use RSA or Ed25519.")
        return base64.b64encode(signature).decode("ascii")

    def _request(self, path, authenticated=True):
        headers = {"Accept": "application/json", "User-Agent": "Kalshi-Control-Center-Demo/1.0"}
        if authenticated:
            key_id, pem = self._credentials()
            timestamp = str(int(time.time() * 1000))
            signed_path = "/trade-api/v2" + path.split("?", 1)[0]
            headers.update({
                "KALSHI-ACCESS-KEY": key_id,
                "KALSHI-ACCESS-TIMESTAMP": timestamp,
                "KALSHI-ACCESS-SIGNATURE": self._sign(pem, timestamp, "GET", signed_path),
            })
        req = urllib.request.Request(DEMO_READ_BASE + path, headers=headers, method="GET")
        try:
            with self.opener(req, timeout=15) as response:
                data = json.loads(response.read().decode("utf-8"))
                if not isinstance(data, dict):
                    raise RuntimeError("Unexpected response from Kalshi Demo.")
                return data
        except urllib.error.HTTPError as exc:
            raise RuntimeError("Kalshi Demo returned HTTP " + str(exc.code) + ". Check that these are Demo credentials with read permissions.") from None

    def public_markets(self, limit=50):
        query = urllib.parse.urlencode({"limit": min(max(int(limit), 1), 100), "status": "open"})
        return self._request("/markets?" + query, authenticated=False).get("markets", [])

    def account_snapshot(self):
        balance = self._request("/portfolio/balance")
        positions = self._request("/portfolio/positions?count_filter=position")
        return {
            "configured": True,
            "authenticated": True,
            "environment": "demo",
            "balance": balance,
            "positions": positions.get("market_positions", positions.get("positions", [])),
            "message": "Kalshi Demo authentication is working. This connection is isolated from Production.",
        }


def demo_status(environ=None):
    env = environ if environ is not None else os.environ
    configured = bool(env.get("KALSHI_DEMO_API_KEY_ID", "").strip() and
                      env.get("KALSHI_DEMO_PRIVATE_KEY", "").strip())
    if not configured:
        return {
            "configured": False, "authenticated": False, "environment": "demo",
            "message": "Add the separate Demo API Key ID and private key to Render. Production keys are not accepted here.",
        }
    try:
        return KalshiDemoClient(env).account_snapshot()
    except Exception as exc:
        print("kalshi_demo_auth_error", type(exc).__name__)
        return {
            "configured": True, "authenticated": False, "environment": "demo",
            "message": str(exc) if isinstance(exc, DemoConfigError) else "Demo authentication failed. Verify the Demo key pair and its read permissions.",
        }
