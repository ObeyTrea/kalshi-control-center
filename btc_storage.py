"""Database routing for BTC research data, separate from the operational risk ledger."""
from __future__ import annotations

import os


def validation_database_url(environ=None):
    """Prefer the Neon research store; fall back to the legacy risk DB for compatibility."""
    env = os.environ if environ is None else environ
    for key in ("BTC_VALIDATION_DB", "LIVE_RISK_DB"):
        value = str(env.get(key, "") or "").strip()
        if value.startswith(("postgres://", "postgresql://")):
            return value
    return None
