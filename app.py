import base64
import hmac
import json
import os
import time
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from html import escape
from decimal import Decimal, InvalidOperation
from paper_engine import PaperEngine
from btc_prediction import run_prediction, PredictionDataError
from independent_btc import run_independent_prediction, IndependentSignalError
from btc_reference_benchmark import build_reference_benchmark, record_reference_snapshot, ReferenceBenchmarkError
from kalshi_demo import KalshiDemoClient, demo_status
from demo_auto import run_demo_prediction_order, reconcile_demo_orders
from kalshi_live import KalshiLiveOrderClient, MAX_ORDER_CENTS, MAX_DAILY_RISK_CENTS
from position_reconciliation import reconcile_position_books
from kalshi_account_history_sync import start_account_history_collector
from live_auto import start_live_hourly_scheduler, seconds_until_next_quarter_hour
from btc_official_settlements import start_official_settlement_collector
from hourly_observation import start_quarter_hour_observation_collector
from independent_public_btc_collector import start_independent_public_btc_collector
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, ed25519, rsa

API_BASE = "https://external-api-read.kalshi.com/trade-api/v2"
PAPER = PaperEngine()
RATE = {}


def production_private_pem():
    # Prefer Render Secret File; allow env-var PEM as a compatibility fallback.
    key_path = os.environ.get("KALSHI_PRIVATE_KEY_PATH", "").strip()
    if key_path:
        with open(key_path, "r", encoding="utf-8") as key_file:
            return key_file.read().strip()
    return os.environ.get("KALSHI_PRIVATE_KEY", "").replace("\\n", "\n").strip()


def kalshi_private_get(path):
    key_id = os.environ.get("KALSHI_API_KEY_ID", "").strip()
    pem = production_private_pem()
    if not key_id or not pem:
        raise RuntimeError("Kalshi Production API Key ID and private key are not configured")
    private_key = serialization.load_pem_private_key(pem.encode("utf-8"), password=None)
    timestamp = str(int(time.time() * 1000))
    signed_path = "/trade-api/v2" + path.split("?", 1)[0]
    message = (timestamp + "GET" + signed_path).encode("utf-8")
    if isinstance(private_key, ed25519.Ed25519PrivateKey):
        signature = private_key.sign(message)
    else:
        signature = private_key.sign(message, padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=hashes.SHA256().digest_size), hashes.SHA256())
    headers = {"KALSHI-ACCESS-KEY": key_id, "KALSHI-ACCESS-TIMESTAMP": timestamp, "KALSHI-ACCESS-SIGNATURE": base64.b64encode(signature).decode("ascii"), "Accept": "application/json", "User-Agent": "Kalshi-Control-Center/1.0"}
    request = urllib.request.Request(API_BASE + path, headers=headers, method="GET")
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))

def production_key_status():
    """Report safe setup diagnostics using the exact same key-source precedence as the request signer."""
    key_id_present = bool(os.environ.get("KALSHI_API_KEY_ID", "").strip())
    key_path = os.environ.get("KALSHI_PRIVATE_KEY_PATH", "").strip()
    env_pem = os.environ.get("KALSHI_PRIVATE_KEY", "").replace("\\n", "\n").strip()

    # Match production_private_pem(): when a Secret File path is configured,
    # it is authoritative. Never report an env PEM as ready while requests
    # are actually attempting to load a different file.
    if key_path:
        source = "secret_file"
        try:
            with open(key_path, "r", encoding="utf-8") as key_file:
                pem = key_file.read().strip()
        except FileNotFoundError:
            return {"key_id_present": key_id_present, "key_source": source, "key_file_present": False, "key_format_valid": False, "ready_to_test": False, "expected_path": key_path, "message": "Production key file is not mounted. Add the matching PEM as a Render Secret File using the exact filename shown below."}
        except OSError:
            return {"key_id_present": key_id_present, "key_source": source, "key_file_present": False, "key_format_valid": False, "ready_to_test": False, "expected_path": key_path, "message": "Production key file cannot be read. Check the Secret File mount and filename."}
    else:
        source = "environment" if env_pem else "missing"
        pem = env_pem

    if not key_id_present or not pem:
        return {"key_id_present": key_id_present, "key_source": source, "key_file_present": bool(pem), "key_format_valid": False, "ready_to_test": False, "expected_path": key_path or None, "message": "Production API Key ID or private key is missing."}
    try:
        key = serialization.load_pem_private_key(pem.encode("utf-8"), password=None)
        supported = isinstance(key, (ed25519.Ed25519PrivateKey, rsa.RSAPrivateKey))
        if not supported:
            raise ValueError("Unsupported key type")
        return {"key_id_present": True, "key_source": source, "key_file_present": True, "key_format_valid": True, "ready_to_test": True, "expected_path": key_path or None, "message": "Key file is present and PEM parsing succeeded. Next, verify the key pair with a read-only Kalshi request."}
    except Exception:
        return {"key_id_present": key_id_present, "key_source": source, "key_file_present": bool(pem), "key_format_valid": False, "ready_to_test": False, "expected_path": key_path or None, "message": "Private key file was found, but its PEM format could not be parsed. Confirm it is the original matching private-key file."}

def private_account_snapshot():
    status = production_key_status()
    if not status["ready_to_test"]:
        return {"configured": False, "authenticated": False, "setup": status, "message": status["message"]}
    try:
        from kalshi_account_read import read_private_account
        account = read_private_account(kalshi_private_get, page_size=100, max_pages=3)
        return {
            "configured": True, "authenticated": True, "setup": status,
            **account,
            "message": "Authenticated read-only account connection is working for balance, positions, orders, and fills.",
        }
    except urllib.error.HTTPError as exc:
        print("kalshi_auth_http_error", exc.code)
        return {"configured": True, "authenticated": False, "setup": status, "message": "Kalshi rejected the read-only account request. Confirm the Production Key ID and PEM are a matching pair and the key has account-read permission."}
    except Exception as exc:
        print("kalshi_auth_error", type(exc).__name__)
        return {"configured": True, "authenticated": False, "setup": status, "message": "Read-only account check failed. Check the service logs for the error type; key contents are never logged."}

def account_position_reconciliation_snapshot():
    """Return a blocked status without reading Kalshi account or order records."""
    return {
        "status": "ACCOUNT_RECORD_ACCESS_DISABLED",
        "configured": False,
        "authenticated": False,
        "message": "Kalshi account and order record access is disabled for this project workflow.",
        "orders_submitted": False,
        "orders_cancelled": False,
        "ledger_written": False,
        "execution_allowed": False,
        "account_records_accessed": False,
    }


def start_demo_readonly_verifier():
    """Verify Demo credentials and public market access without submitting orders."""
    def worker():
        while True:
            try:
                setup = demo_status()
                demo_client = KalshiDemoClient()
                markets = (demo_client.public_markets(
                    limit=100, series_ticker="KXBTC15M"
                ) if setup.get("authenticated") else [])
                demo_orders_payload = (demo_client.list_orders(limit=100)
                                       if setup.get("authenticated") else {})
                demo_orders = demo_orders_payload.get("orders", [])
                prior_probe_order_found = any(
                    str(item.get("client_order_id") or "") == "BTC-SENTINEL-DEMO-LIFECYCLE-V1"
                    for item in demo_orders
                )
                btc_markets = [
                    market for market in markets
                    if str(market.get("ticker") or "").startswith("KXBTC15M-")
                ]
                report = {
                    "configured": bool(setup.get("configured")),
                    "authenticated": bool(setup.get("authenticated")),
                    "key_type": setup.get("key_type"),
                    "message": str(setup.get("message", ""))[:160],
                    "open_btc15m_markets": len(btc_markets),
                    "demo_orders_checked": len(demo_orders),
                    "orders_with_client_order_id": sum(bool(item.get("client_order_id")) for item in demo_orders),
                    "prior_probe_order_found": prior_probe_order_found,
                    "sample_market_ticker": btc_markets[0].get("ticker") if btc_markets else None,
                    "orders_submitted": False,
                    "execution_allowed": False,
                }
                print("kalshi_demo_readonly_verification",
                      json.dumps(report), flush=True)
            except Exception as exc:
                print("kalshi_demo_readonly_verification_error",
                      type(exc).__name__, getattr(exc, "code", ""), flush=True)
            time.sleep(6 * 60 * 60)

    threading.Thread(target=worker, name="kalshi-demo-readonly-verifier",
                     daemon=True).start()


def start_production_readonly_verifier():
    """Verify the configured Production key with read-only account calls only."""
    def worker():
        while True:
            try:
                snapshot = private_account_snapshot()
                setup = snapshot.get("setup", {})
                report = {
                    "environment": os.environ.get("KALSHI_ENV", "unset"),
                    "configured": bool(snapshot.get("configured")),
                    "authenticated": bool(snapshot.get("authenticated")),
                    "key_source": setup.get("key_source"),
                    "key_format_valid": bool(setup.get("key_format_valid")),
                    "position_count": len(snapshot.get("positions", [])),
                    "order_count": len(snapshot.get("orders", [])),
                    "fill_count": len(snapshot.get("fills", [])),
                    "historical_sync": (snapshot.get("read_summary") or {}).get("historical_sync"),
                    "live_switch_enabled": os.environ.get("LIVE_TRADING_ENABLED") == "1",
                    "emergency_stop_active": os.environ.get("LIVE_EMERGENCY_STOP", "ON").strip().upper() != "OFF",
                    "risk_ack_present": os.environ.get("LIVE_RISK_ACK") == "I_ACCEPT_LIVE_RISK_LIMITS",
                    "per_order_cap_cents": os.environ.get("LIVE_MAX_TRADE_CENTS"),
                    "daily_cap_cents": os.environ.get("LIVE_DAILY_RISK_CAP_CENTS"),
                    "message": str(snapshot.get("message", ""))[:160],
                    "orders_submitted": False,
                    "execution_allowed": False,
                }
                print("kalshi_production_readonly_verification",
                      json.dumps(report), flush=True)
            except Exception as exc:
                print("kalshi_production_readonly_verification_error",
                      type(exc).__name__, flush=True)
            time.sleep(6 * 60 * 60)

    threading.Thread(target=worker, name="kalshi-production-readonly-verifier",
                     daemon=True).start()


def start_production_reconciliation_worker():
    """Reconcile existing Production reservations with read-only exchange state."""
    def worker():
        first = True
        while True:
            try:
                database_url = os.environ.get("LIVE_RISK_DB", "").strip()
                if not database_url.startswith(("postgres://", "postgresql://")):
                    result = {"status": "DATABASE_UNAVAILABLE",
                              "orders_submitted": False, "execution_allowed": False}
                else:
                    from kalshi_live import DailyRiskLedger
                    from production_lifecycle import run_production_reconciliation
                    ledger = DailyRiskLedger(database_url)
                    result = run_production_reconciliation(kalshi_private_get, ledger)
                if first or result.get("status") != "NO_PENDING_RESERVATIONS":
                    print("kalshi_production_reconciliation",
                          json.dumps(result, default=str), flush=True)
                first = False
            except Exception as exc:
                print("kalshi_production_reconciliation_error",
                      type(exc).__name__, flush=True)
            time.sleep(60)

    threading.Thread(target=worker, name="kalshi-production-reconciliation",
                     daemon=True).start()


def get_open_markets():
    query = urllib.parse.urlencode({"limit": 100, "status": "open"})
    req = urllib.request.Request(
        API_BASE + "/markets?" + query,
        headers={"User-Agent": "Kalshi-Control-Center/1.0", "Accept": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=15) as response:
        payload = json.loads(response.read().decode("utf-8"))
    return payload.get("markets", [])

def dollars(value):
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None

def price_display(value):
    number = dollars(value)
    return "—" if number is None else f"${number:.2f}"

def signal_for(market):
    bid = dollars(market.get("yes_bid_dollars"))
    ask = dollars(market.get("yes_ask_dollars"))
    if bid is None and market.get("yes_bid") is not None:
        bid = Decimal(str(market["yes_bid"])) / 100
    if ask is None and market.get("yes_ask") is not None:
        ask = Decimal(str(market["yes_ask"])) / 100
    if bid is None or ask is None or ask < bid:
        return ("INSUFFICIENT DATA", "A valid YES bid and ask are not both available.")
    spread = ask - bid
    if spread <= Decimal("0.03"):
        return ("TIGHT SPREAD", f"YES bid/ask spread is {spread:.2%}; this is a liquidity observation, not a direction prediction.")
    return ("WIDE SPREAD", f"YES bid/ask spread is {spread:.2%}; wider spreads can increase execution costs.")

def market_payload(markets):
    result = []
    for m in markets:
        sig, why = signal_for(m)
        result.append({
            "ticker": str(m.get("ticker", "")),
            "title": str(m.get("title") or m.get("subtitle") or "Untitled market"),
            "status": str(m.get("status", "")),
            "yes_bid": price_display(m.get("yes_bid_dollars") if m.get("yes_bid_dollars") is not None else (Decimal(str(m["yes_bid"]))/100 if m.get("yes_bid") is not None else None)),
            "yes_ask": price_display(m.get("yes_ask_dollars") if m.get("yes_ask_dollars") is not None else (Decimal(str(m["yes_ask"]))/100 if m.get("yes_ask") is not None else None)),
            "last": price_display(m.get("last_price_dollars") if m.get("last_price_dollars") is not None else (Decimal(str(m["last_price"]))/100 if m.get("last_price") is not None else None)),
            "volume": str(m.get("volume_fp") or m.get("volume") or "—"),
            "signal": sig,
            "reason": why
        })
    return result

def durable_ledger_status():
    """Read-only connectivity check for the configured durable PostgreSQL risk ledger."""
    from kalshi_live import DailyRiskLedger
    database_url = os.environ.get("LIVE_RISK_DB", "").strip()
    if not database_url.startswith(("postgres://", "postgresql://")):
        return {"connected": False, "configured": False, "live_trading_enabled": False}
    ledger = DailyRiskLedger(database_url)
    committed = ledger.committed_today()
    return {
        "connected": True,
        "configured": True,
        "committed_risk_today_cents": committed,
        "daily_risk_cap_cents": MAX_DAILY_RISK_CENTS,
        "risk_day_timezone": "UTC",
        "risk_measurement": "worst_case_committed_all_in_exposure_not_realized_pnl",
        "live_trading_enabled": False,
    }


def production_readiness_snapshot():
    """Return safe, read-only Production readiness diagnostics; never enables trading."""
    blockers = []
    production_mode = os.environ.get("KALSHI_ENV", "").strip().lower() == "production"
    key_setup = production_key_status()
    account = {"configured": False, "authenticated": False, "message": "Kalshi account-record access is disabled."}
    try:
        ledger = durable_ledger_status()
    except Exception as exc:
        print("live_readiness_ledger_error", type(exc).__name__)
        ledger = {"connected": False, "configured": bool(os.environ.get("LIVE_RISK_DB"))}

    risk_caps = (
        os.environ.get("LIVE_MAX_TRADE_CENTS") == str(MAX_ORDER_CENTS)
        and os.environ.get("LIVE_DAILY_RISK_CAP_CENTS") == str(MAX_DAILY_RISK_CENTS)
    )
    emergency_stop_active = os.environ.get("LIVE_EMERGENCY_STOP", "ON").strip().upper() != "OFF"
    try:
        from btc_validation import validation_status
        strategy_validation = validation_status()
    except Exception as exc:
        print("live_readiness_strategy_validation_error", type(exc).__name__)
        strategy_validation = {"status": "UNAVAILABLE", "validation_gates": {}}
    strategy_validated = (
        strategy_validation.get("status") == "PASS"
        and all(strategy_validation.get("validation_gates", {}).values())
    )
    live_switch_enabled = os.environ.get("LIVE_TRADING_ENABLED") == "1"
    live_auto_switch_enabled = os.environ.get("LIVE_AUTO_TRADING_ENABLED") == "1"
    checks = {
        "production_environment": production_mode,
        "production_key_format_valid": bool(key_setup.get("ready_to_test")),
        "production_read_only_authentication": bool(account.get("authenticated")),
        "durable_postgres_ledger": bool(ledger.get("connected")),
        "risk_caps_configured": risk_caps,
        "emergency_stop_active": emergency_stop_active,
        "live_switch_disabled": not live_switch_enabled,
        "live_auto_switch_disabled": not live_auto_switch_enabled,
        # This remains false until actual Production YES/NO order, fill,
        # cancellation, settlement, and restart evidence is persisted.
        "complete_yes_no_order_lifecycle": False,
        "strategy_validated_out_of_sample": strategy_validated,
    }
    operational_keys = (
        "production_environment", "production_key_format_valid",
        "production_read_only_authentication", "durable_postgres_ledger",
        "risk_caps_configured", "complete_yes_no_order_lifecycle",
        "strategy_validated_out_of_sample",
    )
    operational_ready = all(checks[key] for key in operational_keys)
    execution_allowed = (
        operational_ready and live_switch_enabled and live_auto_switch_enabled
        and not emergency_stop_active
        and os.environ.get("LIVE_RISK_ACK") == "I_ACCEPT_LIVE_RISK_LIMITS"
    )
    blocker_messages = {
        "production_environment": "Kalshi Production environment is not selected.",
        "production_key_format_valid": "Production private-key file and key ID are not verified.",
        "production_read_only_authentication": "Production read-only account authentication has not passed.",
        "durable_postgres_ledger": "Durable PostgreSQL risk ledger is not reachable.",
        "risk_caps_configured": "Exact $1,000 all-in per-order and $100 daily committed-exposure caps are not configured.",
        "emergency_stop_active": "Emergency stop must remain active until the final controlled release.",
        "complete_yes_no_order_lifecycle": "Complete YES/NO order, fill, cancel, settlement, and restart reconciliation is not implemented and tested.",
        "strategy_validated_out_of_sample": "BTC 15-minute strategy has not passed fee-aware out-of-sample validation.",
    }
    for key in operational_keys:
        if not checks[key]:
            blockers.append(blocker_messages[key])
    return {
        "ready_for_live_trading": operational_ready,
        "operational_ready": operational_ready,
        "execution_allowed": execution_allowed,
        "live_trading_enabled": live_switch_enabled,
        "live_auto_trading_enabled": live_auto_switch_enabled,
        "emergency_stop_active": emergency_stop_active,
        "checks": checks,
        "blockers": blockers,
        "account_message": account.get("message", "Production account status unavailable."),
        "ledger_configured": bool(ledger.get("configured")),
        "strategy_validation": strategy_validation,
        "risk_policy": {
            "max_order_all_in_cents": MAX_ORDER_CENTS,
            "daily_committed_exposure_cap_cents": MAX_DAILY_RISK_CENTS,
            "daily_budget_timezone": "UTC",
            "measures_realized_loss": False,
            "execution_allowed": False,
        },
    }



def manual_live_order_authorization_snapshot():
    """Fail-closed manual-order gate without reading Kalshi account/order records.

    Account authentication and complete YES/NO lifecycle evidence remain
    explicit blockers until separately reviewed and approved. This function
    intentionally performs no Kalshi network requests.
    """
    blockers = []
    key_setup = production_key_status()
    try:
        ledger = durable_ledger_status()
    except Exception as exc:
        print("manual_live_readiness_ledger_error", type(exc).__name__)
        ledger = {"connected": False, "configured": bool(os.environ.get("LIVE_RISK_DB"))}
    try:
        from btc_validation import validation_status
        validation = validation_status()
    except Exception as exc:
        print("manual_live_readiness_validation_error", type(exc).__name__)
        validation = {"status": "UNAVAILABLE", "validation_gates": {}}

    gates = validation.get("validation_gates") or {}
    required_validation_gates = (
        "at_least_500_out_of_sample_markets",
        "at_least_100_qualifying_holdout_trades",
        "positive_fee_and_slippage_adjusted_pnl",
        "model_brier_beats_market_midpoint_baseline",
    )
    checks = {
        "production_environment": os.environ.get("KALSHI_ENV", "").strip().lower() == "production",
        "production_key_format_valid": bool(key_setup.get("ready_to_test")),
        # Do not call private_account_snapshot(): account records are outside
        # this route's authorized scope.
        "production_read_only_authentication": False,
        "durable_postgres_ledger": bool(ledger.get("connected")),
        "risk_caps_configured": (
            os.environ.get("LIVE_MAX_TRADE_CENTS") == str(MAX_ORDER_CENTS)
            and os.environ.get("LIVE_DAILY_RISK_CAP_CENTS") == str(MAX_DAILY_RISK_CENTS)
        ),
        "emergency_stop_released": os.environ.get("LIVE_EMERGENCY_STOP", "ON").strip().upper() == "OFF",
        "live_switch_enabled": os.environ.get("LIVE_TRADING_ENABLED") == "1",
        "live_auto_switch_enabled": os.environ.get("LIVE_AUTO_TRADING_ENABLED") == "1",
        "risk_acknowledged": os.environ.get("LIVE_RISK_ACK") == "I_ACCEPT_LIVE_RISK_LIMITS",
        # Never infer lifecycle completion from source code or mocked orders.
        "complete_yes_no_order_lifecycle": False,
        "strategy_validated_out_of_sample": (
            validation.get("status") == "PASS"
            and all(gates.get(key) is True for key in required_validation_gates)
        ),
    }
    messages = {
        "production_environment": "Production environment is not selected.",
        "production_key_format_valid": "Production key format is not verified.",
        "production_read_only_authentication": "Production read-only account authentication is not verified; account-record access is intentionally not performed by this route.",
        "durable_postgres_ledger": "Durable PostgreSQL risk ledger is unavailable.",
        "risk_caps_configured": "Exact $1,000 all-in per-order and $100 daily committed-exposure caps are not configured.",
        "emergency_stop_released": "Emergency stop remains active.",
        "live_switch_enabled": "Live trading switch is disabled.",
        "live_auto_switch_enabled": "Live automation switch is disabled.",
        "risk_acknowledged": "Explicit live-risk acknowledgement is missing.",
        "complete_yes_no_order_lifecycle": "Complete YES/NO order, fill, cancellation, settlement, and restart lifecycle is not validated.",
        "strategy_validated_out_of_sample": "BTC strategy has not passed every out-of-sample validation gate.",
    }
    required = tuple(checks)
    blockers.extend(messages[key] for key in required if not checks[key])
    return {
        "execution_allowed": not blockers,
        "ready_for_live_trading": not blockers,
        "checks": checks,
        "blockers": blockers,
        "strategy_validation": validation,
        "account_records_accessed": False,
        "orders_submitted": False,
    }


class Handler(BaseHTTPRequestHandler):
    def send(self, status, content, kind="text/html; charset=utf-8"):
        body = content.encode("utf-8") if isinstance(content, str) else content
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def json_response(self, status, data):
        self.send(status, json.dumps(data).encode("utf-8"), "application/json; charset=utf-8")

    def read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length < 1 or length > 8192:
            raise ValueError("Invalid request size")
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def rate_ok(self):
        now = int(time.time())
        ip = self.client_address[0]
        times = [t for t in RATE.get(ip, []) if now - t < 60]
        if len(times) >= 20:
            RATE[ip] = times
            return False
        times.append(now)
        RATE[ip] = times
        return True

    def authorized(self):
        expected = os.environ.get("APP_PASSWORD")
        if not expected:
            self.send_response(503)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Application password is not configured.")
            return False
        header = self.headers.get("Authorization", "")
        try:
            scheme, encoded = header.split(" ", 1)
            raw = base64.b64decode(encoded, validate=True).decode("utf-8")
            username, separator, password = raw.partition(":")
            if scheme == "Basic" and separator and username == os.environ.get("APP_USERNAME", "operator") and hmac.compare_digest(password, expected):
                return True
        except Exception:
            pass
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Kalshi Control Center"')
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    def do_HEAD(self):
        # Render and HTTP clients may probe the root with HEAD. Return headers
        # without exposing page content or producing BaseHTTPRequestHandler's
        # default 501 response.
        if self.path == "/healthz":
            body = json.dumps({"status": "ok"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if self.path in ("/", "/index.html"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if self.path != "/healthz" and not self.authorized():
            return
        if self.path == "/healthz":
            return self.json_response(200, {"status": "ok"})
        restricted_get_paths = {
            "/api/markets", "/api/btc/prediction-test",
            "/api/btc/independent-prediction", "/api/btc/reference-benchmark",
            "/api/account/status", "/api/account/reconciliation",
            "/api/demo/status", "/api/demo/auto/reconcile",
            "/api/demo/markets", "/api/demo/orders",
        }
        if self.path in restricted_get_paths or self.path.startswith("/api/demo/orders/"):
            return self.json_response(423, {
                "error": "Kalshi account, order, settlement, market, and order-book data access is disabled for this project workflow.",
                "account_records_accessed": False,
                "market_records_accessed": False,
                "execution_allowed": False,
            })
        if self.path == "/api/live-ledger/status":
            try:
                return self.json_response(200, durable_ledger_status())
            except Exception as exc:
                print("live_ledger_check_error", type(exc).__name__)
                return self.json_response(503, {
                    "connected": False,
                    "configured": bool(os.environ.get("LIVE_RISK_DB")),
                    "live_trading_enabled": False,
                    "error": "Durable risk ledger is unavailable; live trading remains disabled.",
                })
        if self.path.startswith("/api/live/orders/"):
            return self.json_response(423, {
                "error": "Kalshi order-record access is disabled for this project workflow.",
                "execution_allowed": False,
                "account_records_accessed": False,
            })
        if self.path == "/api/live-readiness":
            try:
                return self.json_response(200, production_readiness_snapshot())
            except Exception as exc:
                print("live_readiness_check_error", type(exc).__name__)
                return self.json_response(503, {
                    "ready_for_live_trading": False,
                    "live_trading_enabled": False,
                    "error": "Production readiness check failed; live trading remains disabled.",
                })
        if self.path == "/api/markets":
            try:
                return self.json_response(200, {"markets": market_payload(get_open_markets())})
            except Exception as exc:
                print("market_feed_error", type(exc).__name__, str(exc)[:250])
                return self.json_response(502, {"error": "Kalshi public market feed unavailable"})
        if self.path == "/api/btc/prediction-test":
            try:
                prediction = run_prediction()
                # Keep the primary CF-BRTI prediction stream in the same
                # append-only research dataset as independent BTC snapshots.
                # This records observations only; it never labels a trade or
                # enables execution.
                try:
                    from btc_validation import record_observation
                    prediction["observation_persisted"] = record_observation(prediction)
                except Exception as persist_exc:
                    print("btc_observation_persist_error", type(persist_exc).__name__)
                    prediction["observation_persisted"] = False
                return self.json_response(200, prediction)
            except (PredictionDataError, ValueError, KeyError) as exc:
                return self.json_response(503, {"error": str(exc), "real_orders_sent": False})
            except Exception as exc:
                print("btc_prediction_error", type(exc).__name__, str(exc)[:250])
                return self.json_response(502, {"error": "BTC prediction data unavailable", "real_orders_sent": False})
        if self.path == "/api/btc/reference-benchmark":
            try:
                snapshot = build_reference_benchmark()
                try:
                    snapshot["observation_persisted"] = record_reference_snapshot(snapshot)
                except Exception as persist_exc:
                    print("btc_reference_persist_error", type(persist_exc).__name__)
                    snapshot["observation_persisted"] = False
                return self.json_response(200, snapshot)
            except (ReferenceBenchmarkError, ValueError, KeyError) as exc:
                return self.json_response(503, {
                    "error": str(exc),
                    "benchmark_id": "OPEN_BTC_USD_MEDIAN",
                    "execution_allowed": False,
                    "real_orders_sent": False,
                })
            except Exception as exc:
                print("btc_reference_benchmark_error", type(exc).__name__)
                return self.json_response(502, {
                    "error": "Independent BTC reference benchmark unavailable",
                    "execution_allowed": False,
                    "real_orders_sent": False,
                })
        if self.path == "/api/btc/official-settlements/status":
            try:
                from btc_official_settlements import settlement_import_status
                return self.json_response(200, settlement_import_status())
            except Exception as exc:
                print("btc_official_settlement_status_error", type(exc).__name__)
                return self.json_response(503, {"status": "UNAVAILABLE", "official_settlements": 0, "execution_allowed": False})
        if self.path == "/api/btc/connected-status":
            try:
                from btc_connected_status import connected_pipeline_status
                return self.json_response(200, connected_pipeline_status())
            except Exception as exc:
                print("btc_connected_status_error", type(exc).__name__)
                return self.json_response(503, {
                    "status": "CONNECTED_STATUS_UNAVAILABLE",
                    "connected": False,
                    "books_remain_separate": True,
                    "execution_allowed": False,
                    "real_orders_sent": False,
                })
        if self.path == "/api/btc/storage/status":
            try:
                from hourly_observation import storage_status
                return self.json_response(200, storage_status())
            except Exception as exc:
                print("btc_storage_status_error", type(exc).__name__)
                return self.json_response(503, {"status": "STORAGE_STATUS_UNAVAILABLE", "execution_allowed": False})
        if self.path == "/api/btc/official-settlements/status":
            try:
                from btc_official_settlements import settlement_import_status
                return self.json_response(200, settlement_import_status())
            except Exception as exc:
                print("btc_official_settlements_status_error", type(exc).__name__)
                return self.json_response(503, {
                    "status": "OFFICIAL_SETTLEMENT_STATUS_UNAVAILABLE",
                    "official_settlements": 0,
                    "execution_allowed": False,
                })
        if self.path == "/api/btc/validation/status":
            try:
                from btc_validation import validation_status
                return self.json_response(200, validation_status())
            except Exception as exc:
                print("btc_validation_status_error", type(exc).__name__)
                return self.json_response(503, {
                    "status": "VALIDATION_STATUS_UNAVAILABLE",
                    "execution_allowed": False,
                })
        if self.path == "/api/btc/independent-prediction":
            try:
                prediction = run_independent_prediction()
                try:
                    from btc_validation import record_observation
                    prediction["observation_persisted"] = record_observation(prediction)
                except Exception as persist_exc:
                    print("btc_observation_persist_error", type(persist_exc).__name__)
                    prediction["observation_persisted"] = False
                return self.json_response(200, prediction)
            except (IndependentSignalError, ValueError, KeyError) as exc:
                return self.json_response(503, {"error": str(exc), "execution_allowed": False, "real_orders_sent": False})
            except Exception as exc:
                print("independent_btc_signal_error", type(exc).__name__, str(exc)[:250])
                return self.json_response(502, {"error": "Independent BTC signal unavailable", "execution_allowed": False, "real_orders_sent": False})
        if self.path == "/api/paper/status":
            try:
                PAPER.restore_from_neon()
            except Exception as exc:
                print("paper_ledger_restore_error", type(exc).__name__)
            payload = PAPER.status()
            try:
                if PAPER.database_url:
                    from neon_paper_fill_lifecycle import PaperFillLifecycle
                    payload["paper_lifecycle"] = PaperFillLifecycle(
                        database_url=PAPER.database_url,
                        source_store=PAPER.source_store).status()
                else:
                    payload["paper_lifecycle"] = {
                        "status": "NEON_REQUIRED",
                        "orders_by_status": {s: 0 for s in
                            ("SIGNAL","PENDING","PARTIALLY_FILLED","FILLED","REJECTED","EXPIRED","SETTLED")},
                        "fill_records": 0, "filled_contracts": 0,
                        "filled_all_in_cost_cents": 0,
                        "execution_allowed": False, "real_orders_sent": False}
            except Exception as exc:
                print("paper_lifecycle_status_error", type(exc).__name__)
                payload["paper_lifecycle"] = {"status":"UNAVAILABLE",
                    "execution_allowed":False,"real_orders_sent":False}
            return self.json_response(200, payload)
        if self.path == "/api/account/status":
            return self.json_response(200, private_account_snapshot())
        if self.path == "/api/account/reconciliation":
            try:
                return self.json_response(200, account_position_reconciliation_snapshot())
            except Exception as exc:
                print("account_position_reconciliation_error", type(exc).__name__)
                return self.json_response(503, {
                    "status": "UNAVAILABLE", "coverage_complete": False,
                    "books_remain_separate": True, "orders_submitted": False,
                    "orders_cancelled": False, "ledger_written": False,
                    "execution_allowed": False,
                })
        if self.path == "/api/demo/status":
            return self.json_response(200, demo_status())
        if self.path == "/api/demo/auto/reconcile":
            try:
                return self.json_response(200, reconcile_demo_orders())
            except Exception as exc:
                print("demo_reconcile_error", type(exc).__name__)
                return self.json_response(503, {"status":"blocked","reconciled":0,"retry_permitted":False})
        if self.path == "/api/demo/auto/status":
            enabled = os.environ.get("DEMO_AUTO_TRADING_ENABLED") == "1"
            configured = bool(os.environ.get("LIVE_RISK_DB", "").startswith(("postgres://", "postgresql://")))
            return self.json_response(200, {
                "enabled": enabled,
                "environment": "demo",
                "demo_credentials_configured": bool(os.environ.get("KALSHI_DEMO_API_KEY_ID") and (os.environ.get("KALSHI_DEMO_PRIVATE_KEY") or os.environ.get("KALSHI_DEMO_PRIVATE_KEY_PATH"))),
                "durable_risk_ledger_configured": configured,
                "live_trading_enabled": os.environ.get("LIVE_TRADING_ENABLED") == "1",
                "schedule": "hourly at UTC hour boundary",
                "real_orders_sent": False,
            })
        if self.path == "/api/demo/markets":
            try:
                return self.json_response(200, {"markets": market_payload(KalshiDemoClient().public_markets())})
            except Exception as exc:
                print("kalshi_demo_market_error", type(exc).__name__)
                return self.json_response(502, {"error": "Kalshi Demo public market feed unavailable"})
        demo_order_prefix = "/api/demo/orders/"
        if self.path.startswith(demo_order_prefix) and self.path != "/api/demo/orders":
            try:
                order_id = urllib.parse.unquote(self.path[len(demo_order_prefix):].split("?", 1)[0])
                result = KalshiDemoClient().get_order(order_id)
                return self.json_response(200, {"environment": "demo", "order": result})
            except ValueError as exc:
                return self.json_response(400, {"error": str(exc)})
            except Exception as exc:
                print("kalshi_demo_order_read_error", type(exc).__name__)
                return self.json_response(502, {"error": "Could not read Demo order; verify order ID and Demo authentication."})
        if self.path == "/api/demo/orders":
            try:
                result = KalshiDemoClient().list_orders()
                return self.json_response(200, result)
            except Exception as exc:
                print("kalshi_demo_orders_error", type(exc).__name__)
                return self.json_response(502, {"error": "Could not load Demo order history. Verify Demo authentication."})
        if self.path not in ("/", "/index.html"):
            return self.send(404, "Not found")

        page = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self';">
<title>BTC Research & Collection Monitor</title>
<style>
:root{color-scheme:dark}*{box-sizing:border-box}body{font:15px system-ui,sans-serif;max-width:1050px;margin:28px auto;padding:0 16px;background:#0b1119;color:#eef2f7}
h1{font-size:27px;margin-bottom:6px}.muted,small{color:#aab7c6}.card{background:#141f2c;border:1px solid #2c3c50;border-radius:14px;padding:16px;margin:14px 0;overflow:auto}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}.metric{background:#0d1621;padding:12px;border-radius:10px;min-height:100px}
button{font:inherit;padding:10px 14px;border-radius:9px;border:0;background:#2864dc;color:#fff;font-weight:650;cursor:pointer}button:disabled{opacity:.5}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px;color:#d6e0ed;max-height:380px;overflow:auto}
.status{font-weight:650}.ok{color:#9ce7bf}.bad{color:#ffc18c}
@media(max-width:600px){body{margin:14px auto}.card{padding:12px}h1{font-size:23px}}
</style></head><body>
<h1>BTC Research & Collection Monitor</h1>
<p class="muted">Existing independent public BTC collector · CF-BRTI research observations · official KXBTC15M settlement labels · Neon research ledger.</p>
<div class="card"><b>Operating boundary</b><p class="muted">This dashboard reports persisted research and paper-ledger status only. It does not read Kalshi account balances, positions, broad order/fill history, or live order books; it cannot submit or cancel Demo or Production orders. The independent public BTC median remains separate from CF-BRTI and official settlement values.</p></div>
<div class="grid">
 <div class="metric"><b>Research storage</b><p id="storage" class="status">Loading…</p><small id="storageDetail"></small></div>
 <div class="metric"><b>Official settlement archive</b><p id="settlements" class="status">Loading…</p><small id="settlementDetail"></small></div>
 <div class="metric"><b>Model validation</b><p id="validation" class="status">Loading…</p><small id="validationDetail"></small></div>
</div>
<div class="card"><h2>Current validation gates</h2><pre id="gates">Loading…</pre></div>
<div class="card"><h2>Collection recovery</h2><p class="muted">Runs only the existing current-slot public BTC collection recovery guard. It will not replay historical slots, query Kalshi accounts, or submit orders.</p><button id="collect">Check / recover current collection slot</button><p id="collectResult" class="status muted">No recovery requested.</p></div>
<div class="card"><h2>Paper lifecycle ledger</h2><p id="paper" class="status">Loading…</p><pre id="paperDetail"></pre></div>
<div class="card"><h2>Latest service snapshots</h2><pre id="raw">Loading…</pre></div>
<p class="muted">Execution remains fail-closed. Research validation is not authorization for live trading.</p>
<script>
const $=id=>document.getElementById(id);
const pretty=x=>JSON.stringify(x,null,2);
async function get(path){const r=await fetch(path,{cache:"no-store"});const d=await r.json();if(!r.ok)throw Error(d.error||path+" returned HTTP "+r.status);return d;}
async function refresh(){
 const names=["storage","settlements","validation","paper"];
 const paths=["/api/btc/storage/status","/api/btc/official-settlements/status","/api/btc/validation/status","/api/paper/status"];
 const results=await Promise.all(paths.map(async p=>{try{return await get(p)}catch(e){return {status:"UNAVAILABLE",error:e.message}}}));
 const [s,o,v,p]=results;
 $("storage").textContent=s.status|| (s.connected?"CONNECTED":"UNKNOWN");
 $("storage").className="status "+(s.connected===false||s.status==="UNAVAILABLE"?"bad":"ok");
 $("storageDetail").textContent="Existing Neon research store; no schema changes.";
 $("settlements").textContent=(o.status||"UNKNOWN")+" · "+(o.official_settlements??"—")+" records";
 $("settlementDetail").textContent=o.last_settlement_utc?"Latest: "+o.last_settlement_utc:"Existing archive status; no account history read.";
 $("validation").textContent=v.status||"UNKNOWN";
 $("validation").className="status "+(v.status==="PASS"?"ok":"bad");
 $("validationDetail").textContent="Holdout markets: "+(v.holdout_markets??"—")+" · qualifying trades: "+(v.qualifying_holdout_trades??"—")+" · net P&L: "+(v.fee_and_slippage_adjusted_pnl_cents??"—")+" cents";
 $("gates").textContent=pretty(v.validation_gates||v);
 $("paper").textContent=(p.paper_lifecycle?.status||"PAPER LEDGER")+" · "+(p.paper_lifecycle?.fill_records??"—")+" fills · "+(p.paper_lifecycle?.filled_contracts??"—")+" contracts";
 $("paperDetail").textContent=pretty(p.paper_lifecycle||p);
 $("raw").textContent=pretty({storage:s,official_settlements:o,validation:v});
}
$("collect").addEventListener("click",async()=>{$("collect").disabled=true;$("collectResult").textContent="Checking existing collector…";try{const r=await fetch("/api/btc/collect",{method:"POST",headers:{"Content-Type":"application/json"},body:"{}"});const d=await r.json();$("collectResult").textContent=pretty(d);$("collectResult").className="status "+(r.ok?"ok":"bad");await refresh();}catch(e){$("collectResult").textContent=e.message;$("collectResult").className="status bad";}finally{$("collect").disabled=false;}});
refresh();setInterval(refresh,60000);
</script></body></html>"""
        self.send(200, page)

    def do_POST(self):
        if not self.authorized():
            return
        if not self.rate_ok():
            return self.json_response(429, {"error":"Too many requests; wait one minute"})
        try:
            data = self.read_json()
            if self.path in ("/api/live/orders",
                             "/api/demo/auto-trade/run", "/api/demo/orders"):
                return self.json_response(423, {
                    "error": "Exchange collection and order submission are disabled; this service only runs the independent public BTC collector.",
                    "orders_submitted": False,
                    "execution_allowed": False,
                })
            if self.path == "/api/btc/collect":
                # Authenticated watchdog recovery for both existing public
                # research collectors. The CF-BRTI cycle is restricted to the
                # scheduled :10/:25/:40/:55 window and has its own DB freshness
                # guard/lock. Neither path reads private account records or
                # submits exchange orders.
                from independent_public_btc_collector import (
                    recover_independent_public_btc_collection,
                )
                independent_result = recover_independent_public_btc_collection()

                from hourly_observation import (
                    collect_quarter_hour_cycle,
                    seconds_since_latest_collection,
                )
                slot_age = seconds_since_latest_collection()
                if slot_age is not None and slot_age <= 300:
                    cf_brti_result = collect_quarter_hour_cycle(force=False)
                else:
                    cf_brti_result = {
                        "status": "SKIPPED_OUTSIDE_SLOT_WINDOW",
                        "execution_allowed": False,
                        "real_orders_sent": False,
                    }

                independent_ok = independent_result.get("status") in (
                    "SUCCESS", "SKIPPED_RECENT_COLLECTION",
                    "SKIPPED_OUTSIDE_SLOT_WINDOW",
                    "SKIPPED_SLOT_ALREADY_RECORDED",
                )
                cf_brti_ok = cf_brti_result.get("status") in (
                    "COLLECTION_CYCLE_COMPLETED",
                    "SKIPPED_RECENT_COLLECTION",
                    "SKIPPED_OUTSIDE_SLOT_WINDOW",
                )
                status = 200 if independent_ok and cf_brti_ok else 503
                return self.json_response(status, {
                    "status": "RECOVERY_CHECK_COMPLETED" if status == 200 else "RECOVERY_CHECK_INCOMPLETE",
                    "independent_public_btc": independent_result,
                    "cf_brti_validation": cf_brti_result,
                    "execution_allowed": False,
                    "real_orders_sent": False,
                })
            if self.path == "/api/live/orders":
                outcome = str(data.get("outcome", "")).lower()
                if outcome not in ("yes", "no"):
                    return self.json_response(400, {"error": "Outcome must be yes or no."})
                readiness = manual_live_order_authorization_snapshot()
                if not readiness.get("execution_allowed", False):
                    return self.json_response(423, {
                        "error": "Live order submission is locked by the shared readiness gate.",
                        "execution_allowed": False,
                        "orders_submitted": False,
                        "blockers": readiness.get("blockers", []),
                    })
                # The client is constructed only after every shared gate passes.
                client = KalshiLiveOrderClient()
                args = (data.get("ticker"), data.get("price_cents"), data.get("count", "1.00"))
                if outcome == "yes":
                    result = client.place_yes_bid(*args, client_order_id=data.get("client_order_id"))
                else:
                    result = client.place_no_bid(*args, client_order_id=data.get("client_order_id"))
                return self.json_response(201, {"environment": "production", "order": result})
            if self.path == "/api/demo/auto-trade/run":
                result = run_demo_prediction_order()
                status = 201 if result.get("status") == "submitted_demo" else 200
                return self.json_response(status, result)
            if self.path == "/api/demo/orders":
                result = KalshiDemoClient().create_order(
                    data.get("ticker"), data.get("outcome"),
                    data.get("price_cents"), data.get("count", 1)
                )
                return self.json_response(201, {"environment": "demo", "real_money": False, "order": result})
            if self.path == "/api/paper/place":
                return self.json_response(409, {
                    "error": "Manual paper entries are disabled. A paper fill must be created from a timestamped, ticker-matched Kalshi executable ask/depth snapshot.",
                    "execution_allowed": False,
                    "real_order_sent": False,
                })
            if self.path == "/api/paper/settle":
                return self.json_response(409, {
                    "error": "Manual settlement is disabled. Paper P&L is updated only from the official Kalshi settlement archive.",
                    "execution_allowed": False,
                    "real_order_sent": False,
                })
            return self.json_response(404, {"error":"Not found"})
        except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
            return self.json_response(400, {"error":str(exc)})
        except Exception as exc:
            print("paper_action_error", type(exc).__name__, str(exc)[:250])
            return self.json_response(500, {"error":"Paper ledger operation failed"})

    def do_DELETE(self):
        if not self.authorized():
            return
        if not self.rate_ok():
            return self.json_response(429, {"error":"Too many requests; wait one minute"})
        live_prefix = "/api/live/orders/"
        if self.path.startswith(live_prefix):
            return self.json_response(423, {
                "error": "Kalshi order-record access and cancellation are disabled for this project workflow.",
                "execution_allowed": False,
                "account_records_accessed": False,
            })
        prefix = "/api/demo/orders/"
        if self.path.startswith(prefix):
            return self.json_response(423, {
                "error": "Demo order reads and cancellations are disabled for this project workflow.",
                "orders_cancelled": False,
                "execution_allowed": False,
            })
        if not self.path.startswith(prefix):
            return self.json_response(404, {"error":"Not found"})
        parsed = urllib.parse.urlsplit(self.path)
        order_id = urllib.parse.unquote(parsed.path[len(prefix):])
        ticker = urllib.parse.parse_qs(parsed.query).get("market_ticker", [""])[0]
        try:
            result = KalshiDemoClient().cancel_order(order_id, ticker)
            return self.json_response(200, {"environment":"demo", "real_money":False, "result":result})
        except ValueError as exc:
            return self.json_response(400, {"error":str(exc)})
        except Exception as exc:
            print("kalshi_demo_cancel_error", type(exc).__name__)
            return self.json_response(502, {"error":"Demo cancel request failed; verify order ID and Demo authentication."})

    def log_message(self, fmt, *args):
        print("http", self.address_string(), fmt % args)

def start_demo_reconciliation_worker():
    """Reconcile existing Demo orders independently of whether new automation is enabled."""
    if not os.environ.get("LIVE_RISK_DB", "").startswith(("postgres://", "postgresql://")):
        return
    def worker():
        while True:
            try:
                result = reconcile_demo_orders()
                if result.get("reconciled"):
                    print("demo_reconciliation", json.dumps({
                        "status": result.get("status"),
                        "reconciled": result.get("reconciled"),
                    }))
            except Exception as exc:
                print("demo_reconciliation_error", type(exc).__name__)
            time.sleep(60)
    threading.Thread(target=worker, name="demo-order-reconciliation", daemon=True).start()


def start_demo_hourly_scheduler():
    """Run the Demo-only BTC workflow on each 15-minute UTC boundary when enabled."""
    if os.environ.get("DEMO_AUTO_TRADING_ENABLED") != "1":
        return
    def worker():
        while True:
            time.sleep(seconds_until_next_quarter_hour())
            try:
                result = run_demo_prediction_order()
                print("demo_quarter_hour_workflow", json.dumps({
                    "status": result.get("status"),
                    "ticker": result.get("ticker"),
                    "outcome": result.get("outcome"),
                    "order_id": result.get("order_id"),
                    "real_orders_sent": False,
                }))
            except Exception as exc:
                print("demo_quarter_hour_workflow_error", type(exc).__name__)
    threading.Thread(target=worker, name="demo-quarter-hour-predict-order", daemon=True).start()


if __name__ == "__main__":
    # Keep the independent public BTC spot collector running on its own schedule.
    start_independent_public_btc_collector()

    # Build the existing point-in-time BTC validation dataset from read-only
    # public CF-BRTI predictions/order-book snapshots and official public
    # KXBTC15M settlement outcomes. These collectors do not access account
    # records or submit exchange orders. Paper lifecycle records remain separate.
    start_official_settlement_collector()
    start_quarter_hour_observation_collector()

    # The existing Production runner self-disables unless explicitly configured.
    # Its readiness provider remains fail-closed; it cannot submit orders unless
    # every existing lifecycle, validation, and risk gate independently passes.
    start_live_hourly_scheduler(production_readiness_snapshot)

    # Demo execution remains disabled in this service.
    port = int(os.environ.get("PORT", "10000"))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()

    def do_POST(self):
        if not self.authorized():
            return
        if not self.rate_ok():
            return self.json_response(429, {"error":"Too many requests; wait one minute"})
        try:
            data = self.read_json()
            if self.path in ("/api/live/orders",
                             "/api/demo/auto-trade/run", "/api/demo/orders"):
                return self.json_response(423, {
                    "error": "Exchange collection and order submission are disabled; this service only runs the independent public BTC collector.",
                    "orders_submitted": False,
                    "execution_allowed": False,
                })
            if self.path == "/api/btc/collect":
                # Authenticated watchdog recovery for the independent public
                # Coinbase/Kraken/Bitstamp/Gemini collector only. This path
                # cannot read exchange records or submit orders.
                from independent_public_btc_collector import (
                    recover_independent_public_btc_collection,
                )
                result = recover_independent_public_btc_collection()
                status = 200 if result.get("status") in (
                    "SUCCESS", "SKIPPED_RECENT_COLLECTION",
                    "SKIPPED_OUTSIDE_SLOT_WINDOW",
                    "SKIPPED_SLOT_ALREADY_RECORDED",
                ) else 503
                return self.json_response(status, result)
            if self.path == "/api/live/orders":
                outcome = str(data.get("outcome", "")).lower()
                if outcome not in ("yes", "no"):
                    return self.json_response(400, {"error": "Outcome must be yes or no."})
                readiness = manual_live_order_authorization_snapshot()
                if not readiness.get("execution_allowed", False):
                    return self.json_response(423, {
                        "error": "Live order submission is locked by the shared readiness gate.",
                        "execution_allowed": False,
                        "orders_submitted": False,
                        "blockers": readiness.get("blockers", []),
                    })
                # The client is constructed only after every shared gate passes.
                client = KalshiLiveOrderClient()
                args = (data.get("ticker"), data.get("price_cents"), data.get("count", "1.00"))
                if outcome == "yes":
                    result = client.place_yes_bid(*args, client_order_id=data.get("client_order_id"))
                else:
                    result = client.place_no_bid(*args, client_order_id=data.get("client_order_id"))
                return self.json_response(201, {"environment": "production", "order": result})
            if self.path == "/api/demo/auto-trade/run":
                result = run_demo_prediction_order()
                status = 201 if result.get("status") == "submitted_demo" else 200
                return self.json_response(status, result)
            if self.path == "/api/demo/orders":
                result = KalshiDemoClient().create_order(
                    data.get("ticker"), data.get("outcome"),
                    data.get("price_cents"), data.get("count", 1)
                )
                return self.json_response(201, {"environment": "demo", "real_money": False, "order": result})
            if self.path == "/api/paper/place":
                return self.json_response(409, {
                    "error": "Manual paper entries are disabled. A paper fill must be created from a timestamped, ticker-matched Kalshi executable ask/depth snapshot.",
                    "execution_allowed": False,
                    "real_order_sent": False,
                })
            if self.path == "/api/paper/settle":
                return self.json_response(409, {
                    "error": "Manual settlement is disabled. Paper P&L is updated only from the official Kalshi settlement archive.",
                    "execution_allowed": False,
                    "real_order_sent": False,
                })
            return self.json_response(404, {"error":"Not found"})
        except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
            return self.json_response(400, {"error":str(exc)})
        except Exception as exc:
            print("paper_action_error", type(exc).__name__, str(exc)[:250])
            return self.json_response(500, {"error":"Paper ledger operation failed"})

    def do_DELETE(self):
        if not self.authorized():
            return
        if not self.rate_ok():
            return self.json_response(429, {"error":"Too many requests; wait one minute"})
        live_prefix = "/api/live/orders/"
        if self.path.startswith(live_prefix):
            return self.json_response(423, {
                "error": "Kalshi order-record access and cancellation are disabled for this project workflow.",
                "execution_allowed": False,
                "account_records_accessed": False,
            })
        prefix = "/api/demo/orders/"
        if self.path.startswith(prefix):
            return self.json_response(423, {
                "error": "Demo order reads and cancellations are disabled for this project workflow.",
                "orders_cancelled": False,
                "execution_allowed": False,
            })
        if not self.path.startswith(prefix):
            return self.json_response(404, {"error":"Not found"})
        parsed = urllib.parse.urlsplit(self.path)
        order_id = urllib.parse.unquote(parsed.path[len(prefix):])
        ticker = urllib.parse.parse_qs(parsed.query).get("market_ticker", [""])[0]
        try:
            result = KalshiDemoClient().cancel_order(order_id, ticker)
            return self.json_response(200, {"environment":"demo", "real_money":False, "result":result})
        except ValueError as exc:
            return self.json_response(400, {"error":str(exc)})
        except Exception as exc:
            print("kalshi_demo_cancel_error", type(exc).__name__)
            return self.json_response(502, {"error":"Demo cancel request failed; verify order ID and Demo authentication."})

    def log_message(self, fmt, *args):
        print("http", self.address_string(), fmt % args)

def start_demo_reconciliation_worker():
    """Reconcile existing Demo orders independently of whether new automation is enabled."""
    if not os.environ.get("LIVE_RISK_DB", "").startswith(("postgres://", "postgresql://")):
        return
    def worker():
        while True:
            try:
                result = reconcile_demo_orders()
                if result.get("reconciled"):
                    print("demo_reconciliation", json.dumps({
                        "status": result.get("status"),
                        "reconciled": result.get("reconciled"),
                    }))
            except Exception as exc:
                print("demo_reconciliation_error", type(exc).__name__)
            time.sleep(60)
    threading.Thread(target=worker, name="demo-order-reconciliation", daemon=True).start()


def start_demo_hourly_scheduler():
    """Run the Demo-only BTC workflow on each 15-minute UTC boundary when enabled."""
    if os.environ.get("DEMO_AUTO_TRADING_ENABLED") != "1":
        return
    def worker():
        while True:
            time.sleep(seconds_until_next_quarter_hour())
            try:
                result = run_demo_prediction_order()
                print("demo_quarter_hour_workflow", json.dumps({
                    "status": result.get("status"),
                    "ticker": result.get("ticker"),
                    "outcome": result.get("outcome"),
                    "order_id": result.get("order_id"),
                    "real_orders_sent": False,
                }))
            except Exception as exc:
                print("demo_quarter_hour_workflow_error", type(exc).__name__)
    threading.Thread(target=worker, name="demo-quarter-hour-predict-order", daemon=True).start()


if __name__ == "__main__":
    # Keep the independent public BTC spot collector running on its own schedule.
    start_independent_public_btc_collector()

    # Build the existing point-in-time BTC validation dataset from read-only
    # public CF-BRTI predictions/order-book snapshots and official public
    # KXBTC15M settlement outcomes. These collectors do not access account
    # records or submit exchange orders. Paper lifecycle records remain separate.
    start_official_settlement_collector()
    start_quarter_hour_observation_collector()

    # The existing Production runner self-disables unless explicitly configured.
    # Its readiness provider remains fail-closed; it cannot submit orders unless
    # every existing lifecycle, validation, and risk gate independently passes.
    start_live_hourly_scheduler(production_readiness_snapshot)

    # Demo execution remains disabled in this service.
    port = int(os.environ.get("PORT", "10000"))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()