"""Isolated Kalshi Demo API adapter. Never falls back to Production credentials or hosts."""
from __future__ import annotations

import base64
import json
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
