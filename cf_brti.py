"""Read-only client for the official CF Benchmarks BRTI REST API.

This client is intentionally fail-closed. It requires the user's CF Benchmarks
credentials AND an explicit environment acknowledgement that written permission
covers this bot's intended use. It never places orders or accesses Kalshi keys.
"""
from __future__ import annotations

import base64
import json
import math
import os
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

BASE = "https://www.cfbenchmarks.com/api/v1"
VALUES_PATH = "/values"
MAX_AGE_MS = 15_000


class BRTIDataError(RuntimeError):
    pass


def parse_values(payload, now_ms=None, max_age_ms=MAX_AGE_MS):
    """Parse the official CF Benchmarks {payload:[{value,time},...]} response."""
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    if not isinstance(payload, dict) or payload.get("error"):
        raise BRTIDataError("CF Benchmarks returned an error or unexpected response.")
    values = payload.get("payload")
    if not isinstance(values, list) or not values:
        raise BRTIDataError("CF Benchmarks returned no BRTI values.")
    ticks = []
    for row in values:
        if not isinstance(row, dict) or row.get("repeatOfPreviousValue"):
            continue
        try:
            value, stamp = float(row["value"]), int(row["time"])
        except (KeyError, TypeError, ValueError):
            continue
        if math.isfinite(value) and value > 0 and 0 < stamp <= now_ms:
            ticks.append({"value": value, "time_ms": stamp})
    ticks.sort(key=lambda item: item["time_ms"])
    if not ticks:
        raise BRTIDataError("No valid CF Benchmarks BRTI ticks were returned.")
    if now_ms - ticks[-1]["time_ms"] > max_age_ms:
        raise BRTIDataError("CF-BRTI feed is stale; prediction skipped.")
    return ticks


class CFBenchmarksBRTIClient:
    def __init__(self, environ=None, opener=None, clock=None):
        self.env = environ if environ is not None else os.environ
        self.opener = opener or urlopen
        self.clock = clock or (lambda: int(time.time() * 1000))

    def latest_values(self):
        # CF Benchmarks requires a license for the API and written permission
        # for use in financial products. Do not treat a credential alone as consent.
        if self.env.get("CF_BENCHMARKS_WRITTEN_PERMISSION_CONFIRMED", "").strip().lower() != "true":
            raise BRTIDataError(
                "CF Benchmarks written permission for this bot's intended use is not confirmed; feed disabled."
            )
        username = self.env.get("CF_BENCHMARKS_USERNAME", "").strip()
        api_key = self.env.get("CF_BENCHMARKS_API_KEY", "").strip()
        if not username or not api_key:
            raise BRTIDataError("CF Benchmarks API credentials are not configured.")
        query = urlencode({"id": "BRTI", "maxResolution": "PER_SECOND"})
        url = f"{BASE}{VALUES_PATH}?{query}"
        token = base64.b64encode(f"{username}:{api_key}".encode("utf-8")).decode("ascii")
        request = Request(url, headers={
            "Accept": "application/json",
            "Authorization": f"Basic {token}",
            "User-Agent": "Kalshi-Control-Center/1.0",
        })
        try:
            with self.opener(request, timeout=20) as response:
                body = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            if exc.code in (401, 403):
                raise BRTIDataError(
                    "CF Benchmarks rejected access; verify the license, credentials, and BRTI entitlement."
                ) from None
            raise BRTIDataError(f"CF Benchmarks request failed with HTTP {exc.code}.") from None
        except (URLError, TimeoutError, OSError, ValueError):
            raise BRTIDataError("Unable to retrieve BRTI values from CF Benchmarks.") from None
        return parse_values(body, now_ms=self.clock())


# Backwards-compatible import name for existing application modules.
KalshiBRTIClient = CFBenchmarksBRTIClient
