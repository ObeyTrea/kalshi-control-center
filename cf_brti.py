"""Authenticated CF Benchmarks BRTI feed via Kalshi's REST passthrough.

Read-only. Requires a Kalshi API key with CF-BRTI entitlement. Never places orders.
"""
from __future__ import annotations

import base64
import json
import math
import os
import random
import time
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from urllib.parse import urlencode

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, ed25519, rsa

BASE = "https://external-api-read.kalshi.com"
PATH = "/trade-api/v2/cfbenchmarks/values"
MAX_AGE_MS = 15_000
MAX_HTTP_ATTEMPTS = 3
MAX_RETRY_AFTER_SECONDS = 30.0


def _retry_delay(error, attempt):
    """Return a safe bounded delay for a transient upstream response."""
    retry_after = error.headers.get("Retry-After") if error.headers else None
    if retry_after:
        try:
            delay = float(retry_after)
        except (TypeError, ValueError):
            try:
                retry_at = parsedate_to_datetime(retry_after)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                delay = (retry_at - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                delay = 0.0
        if delay > MAX_RETRY_AFTER_SECONDS:
            return None
        if delay > 0:
            return delay
    return min(8.0, 2.0 ** attempt) + random.uniform(0.0, 0.25)


class BRTIDataError(RuntimeError):
    pass


def _private_key(env):
    path = env.get("KALSHI_PRIVATE_KEY_PATH", "").strip()
    pem = ""
    if path:
        try:
            pem = Path(path).read_text(encoding="utf-8").strip()
        except OSError:
            raise BRTIDataError("Configured Kalshi private-key file is unreadable.") from None
    if not pem:
        pem = env.get("KALSHI_PRIVATE_KEY", "").replace("\\n", "\n").strip()
    if not pem:
        raise BRTIDataError("Kalshi signing key is not configured for CF-BRTI read access.")
    try:
        key = serialization.load_pem_private_key(pem.encode(), password=None)
    except (TypeError, ValueError):
        raise BRTIDataError("Kalshi signing key is not a valid PEM key.") from None
    if not isinstance(key, (ed25519.Ed25519PrivateKey, rsa.RSAPrivateKey)):
        raise BRTIDataError("Unsupported Kalshi signing key type.")
    if isinstance(key, rsa.RSAPrivateKey) and key.key_size < 2048:
        raise BRTIDataError("RSA signing key must be at least 2048 bits.")
    return key


def _sign(key, timestamp, method, path):
    message = f"{timestamp}{method}{path.split('?', 1)[0]}".encode()
    if isinstance(key, ed25519.Ed25519PrivateKey):
        signature = key.sign(message)
    else:
        signature = key.sign(
            message, padding.PSS(mgf=padding.MGF1(hashes.SHA256()),
                                 salt_length=padding.PSS.DIGEST_LENGTH),
            hashes.SHA256())
    return base64.b64encode(signature).decode("ascii")


def parse_values(payload, now_ms=None, max_age_ms=MAX_AGE_MS):
    """Parse the Kalshi passthrough envelope and return fresh, ordered BRTI ticks."""
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    if not isinstance(payload, dict):
        raise BRTIDataError("Unexpected CF-BRTI response envelope.")
    data = payload.get("data", payload)
    if not isinstance(data, dict) or data.get("error"):
        raise BRTIDataError("CF-BRTI provider returned an error or unexpected payload.")
    values = data.get("payload")
    if not isinstance(values, list) or not values:
        raise BRTIDataError("CF-BRTI response contains no published values.")
    ticks = []
    for row in values:
        if not isinstance(row, dict) or row.get("repeatOfPreviousValue"):
            continue
        try:
            value, stamp = float(row["value"]), int(row["time"])
        except (KeyError, TypeError, ValueError):
            continue
        if math.isfinite(value) and value > 0 and stamp > 0 and stamp <= now_ms:
            ticks.append({"value": value, "time_ms": stamp})
    ticks.sort(key=lambda item: item["time_ms"])
    if not ticks:
        raise BRTIDataError("No valid CF-BRTI ticks were returned.")
    if now_ms - ticks[-1]["time_ms"] > max_age_ms:
        raise BRTIDataError("CF-BRTI feed is stale; prediction skipped.")
    return ticks


class KalshiBRTIClient:
    def __init__(self, environ=None, opener=None, clock=None):
        self.env = environ if environ is not None else os.environ
        self.opener = opener or urlopen
        self.clock = clock or (lambda: int(time.time() * 1000))

    def latest_values(self):
        key_id = self.env.get("KALSHI_API_KEY_ID", "").strip()
        if not key_id:
            raise BRTIDataError("Kalshi API key ID is not configured for CF-BRTI read access.")
        key = _private_key(self.env)
        query = urlencode({"id": "BRTI", "maxResolution": "PER_SECOND"})
        url = f"{BASE}{PATH}?{query}"
        timestamp = str(self.clock())
        signature = _sign(key, timestamp, "GET", PATH)
        request = Request(url, headers={
            "Accept": "application/json",
            "KALSHI-ACCESS-KEY": key_id,
            "KALSHI-ACCESS-TIMESTAMP": timestamp,
            "KALSHI-ACCESS-SIGNATURE": signature,
            "User-Agent": "Kalshi-Control-Center/1.0",
        })
        body = None
        for attempt in range(MAX_HTTP_ATTEMPTS):
            try:
                with self.opener(request, timeout=15) as response:
                    body = json.loads(response.read().decode("utf-8"))
                break
            except HTTPError as exc:
                if exc.code in (401, 403):
                    raise BRTIDataError("Kalshi rejected CF-BRTI access; verify API permissions and BRTI entitlement.") from None
                if exc.code not in (429, 500, 502, 503, 504) or attempt == MAX_HTTP_ATTEMPTS - 1:
                    remaining = exc.headers.get("X-RateLimit-Remaining") if exc.headers else None
                    reset = exc.headers.get("X-RateLimit-Reset") if exc.headers else None
                    detail = f"Kalshi CF-BRTI request failed with HTTP {exc.code} after {attempt + 1} attempt(s)."
                    if remaining is not None or reset is not None:
                        detail += f" Rate-limit remaining={remaining or 'unknown'}, reset={reset or 'unknown'}."
                    raise BRTIDataError(detail) from None
                delay = _retry_delay(exc, attempt)
                if delay is None:
                    raise BRTIDataError("Kalshi CF-BRTI rate limit requested a retry delay longer than the collector's 30-second safety window; skipped this collection slot.") from None
                time.sleep(delay)
            except (URLError, TimeoutError, OSError, ValueError):
                raise BRTIDataError("Unable to retrieve CF-BRTI values from Kalshi.") from None
        if body is None:
            raise BRTIDataError("Kalshi CF-BRTI values were unavailable after retry handling.")
        return parse_values(body, now_ms=self.clock())
