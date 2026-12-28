"""Authenticated, read-only historical Kalshi account collector and Neon audit sync.

Actual Production account records are stored in dedicated append-only snapshot
tables. They are never inserted into or merged with the paper-trading ledger.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
import urllib.error
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
from urllib.parse import urlencode, urlsplit

PAGE_SIZE = 100
MAX_PAGES_PER_SURFACE = 5000
RETRYABLE = {429, 500, 502, 503, 504}


def _utc_now():
    return datetime.now(timezone.utc).isoformat()


def _retrying_authenticated_get(private_get, path, max_attempts=4):
    """Retry transient authenticated GET failures without retrying auth errors."""
    for attempt in range(max_attempts):
        try:
            return private_get(path)
        except urllib.error.HTTPError as exc:
            if exc.code not in RETRYABLE or attempt + 1 >= max_attempts:
                raise
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            try:
                delay = float(retry_after) if retry_after is not None else 0.0
            except (TypeError, ValueError):
                delay = 0.0
            time.sleep(min(20.0, max(delay, 2.0 ** (attempt + 1))))
        except (urllib.error.URLError, TimeoutError):
            if attempt + 1 >= max_attempts:
                raise
            time.sleep(min(8.0, 2.0 ** (attempt + 1)))
    raise RuntimeError("Authenticated account history request exhausted retry attempts.")


def _rows(payload, key):
    if not isinstance(payload, dict):
        return []
    rows = payload.get(key)
    if rows is None and isinstance(payload.get("data"), dict):
        rows = payload["data"].get(key)
    return rows if isinstance(rows, list) else []


def _cursor(payload):
    if not isinstance(payload, dict):
        return None
    value = payload.get("cursor")
    if value is None and isinstance(payload.get("data"), dict):
        value = payload["data"].get("cursor")
    return value or None


def _cursor_hash(value):
    return hashlib.sha256(str(value or "").encode()).hexdigest() if value else None


def _same_number(left, right):
    try:
        return Decimal(str(left)) == Decimal(str(right))
    except (InvalidOperation, TypeError, ValueError):
        return str(left) == str(right)


def _identity(kind, row):
    if kind == "orders":
        value = row.get("order_id") or row.get("exchange_order_id")
    elif kind == "fills":
        value = row.get("fill_id") or row.get("trade_id")
    else:
        ticker = row.get("ticker") or row.get("market_ticker")
        if not ticker:
            value = None
        else:
            value = "|".join((str(ticker), str(row.get("subaccount", "")),
                              str(row.get("exchange_index", ""))))
    if value:
        return str(value)
    # Preserve unkeyed source rows without conflating them.
    return "sha256:" + hashlib.sha256(
        json.dumps(row, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def _paginate(get, endpoint, key, params=None, *, max_pages=MAX_PAGES_PER_SURFACE):
    base = dict(params or {})
    base["limit"] = PAGE_SIZE
    cursor = None
    seen_cursors = set()
    rows_by_id = {}
    page_provenance = []
    pages = 0
    while True:
        if pages >= max_pages:
            raise RuntimeError(f"Pagination safety cap reached for {endpoint}; collection is incomplete")
        request_params = dict(base)
        if cursor:
            if cursor in seen_cursors:
                raise RuntimeError(f"Repeated cursor returned by {endpoint}")
            seen_cursors.add(cursor)
            request_params["cursor"] = cursor
        payload = get(endpoint + "?" + urlencode(request_params))
        pages += 1
        fetched_at = _utc_now()
        page_rows = _rows(payload, key)
        cursor_out = _cursor(payload)
        for row in page_rows:
            if not isinstance(row, dict):
                continue
            identity = _identity(key, row)
            if identity not in rows_by_id:
                rows_by_id[identity] = {
                    "identity_key": identity,
                    "record": row,
                    "source_endpoints": [endpoint],
                    "first_page": pages,
                    "last_page": pages,
                    "first_fetched_at_utc": fetched_at,
                    "last_fetched_at_utc": fetched_at,
                }
            else:
                item = rows_by_id[identity]
                if endpoint not in item["source_endpoints"]:
                    item["source_endpoints"].append(endpoint)
                item["last_page"] = pages
                item["last_fetched_at_utc"] = fetched_at
        page_provenance.append({
            "page": pages,
            "fetched_at_utc": fetched_at,
            "rows_returned": len(page_rows),
            "cursor_in_sha256": _cursor_hash(cursor),
            "cursor_out_sha256": _cursor_hash(cursor_out),
        })
        if not cursor_out:
            break
        cursor = cursor_out
    return {
        "items": list(rows_by_id.values()),
        "pages_read": pages,
        "rows_returned": sum(p["rows_returned"] for p in page_provenance),
        "unique_count": len(rows_by_id),
        "duplicate_count": sum(p["rows_returned"] for p in page_provenance) - len(rows_by_id),
        "truncated": False,
        "pages": page_provenance,
    }


def _discover_subaccounts(get):
    """Read-only inventory. A restricted key may expose only its locked subaccount."""
    payload = get("/portfolio/subaccounts/balances")
    balances = _rows(payload, "subaccount_balances")
    if not isinstance(balances, list) or not balances:
        raise RuntimeError("Kalshi subaccount inventory returned no visible balances; account history sync is not certified.")
    by_pair = {}
    for row in balances:
        if not isinstance(row, dict):
            continue
        number = row.get("subaccount_number")
        exchange_index = row.get("exchange_index")
        try:
            number = int(number)
            exchange_index = int(exchange_index) if exchange_index is not None else None
        except (TypeError, ValueError):
            raise RuntimeError("Kalshi subaccount inventory contained an invalid subaccount or exchange index.")
        if not 0 <= number <= 63:
            raise RuntimeError("Kalshi subaccount inventory returned an out-of-range subaccount number.")
        key = (number, exchange_index)
        by_pair[key] = {
            "subaccount_number": number,
            "exchange_index": exchange_index,
            "balance": row.get("balance"),
            "updated_ts": row.get("updated_ts"),
        }
    if not by_pair:
        raise RuntimeError("Kalshi subaccount inventory contained no valid subaccount rows.")
    return sorted(by_pair.values(), key=lambda item: (item["subaccount_number"], item["exchange_index"] or 0))


def collect_authenticated_history(private_get):
    """Collect live/archive account records for every subaccount visible to this API key."""
    started = _utc_now()
    sync_id = str(uuid.uuid4())
    get = lambda path: _retrying_authenticated_get(private_get, path)
    cutoff = {}
    try:
        cutoff_payload = get("/historical/cutoff")
        cutoff = cutoff_payload if isinstance(cutoff_payload, dict) else {}
    except Exception as exc:
        cutoff = {"cutoff_read_error": type(exc).__name__}

    inventory = _discover_subaccounts(get)
    visible_numbers = sorted({item["subaccount_number"] for item in inventory})
    configured = os.environ.get("KALSHI_ACCOUNT_SUBACCOUNT", "").strip()
    if configured:
        try:
            requested = int(configured)
        except ValueError:
            raise ValueError("KALSHI_ACCOUNT_SUBACCOUNT must be an integer between 0 and 63")
        if not 0 <= requested <= 63:
            raise ValueError("KALSHI_ACCOUNT_SUBACCOUNT must be between 0 and 63")
        if requested not in visible_numbers:
            raise RuntimeError("Configured subaccount is not present in the authenticated subaccount inventory.")
        visible_numbers = [requested]

    surfaces = {}
    merged = {"orders": {}, "fills": {}, "positions": {}, "settlements": {}}
    endpoint_specs = (
        ("orders_live", "/portfolio/orders", "orders", {}),
        ("orders_historical", "/historical/orders", "orders", {}),
        ("fills_live", "/portfolio/fills", "fills", {}),
        ("fills_historical", "/historical/fills", "fills", {}),
        ("positions_live", "/portfolio/positions", "market_positions", {"settlement_status": "all"}),
        ("positions_historical", "/historical/positions", "market_positions", {}),
        ("settlements_live", "/portfolio/settlements", "settlements", {}),
    )
    for subaccount in visible_numbers:
        scope = {"subaccount": subaccount}
        for suffix, endpoint, key, extra in endpoint_specs:
            name = suffix if len(visible_numbers) == 1 else f"subaccount_{subaccount}_{suffix}"
            result = _paginate(get, endpoint, key, {**scope, **extra})
            for item in result["items"]:
                record = dict(item["record"])
                record["collector_subaccount_number"] = subaccount
                if key in {"market_positions", "settlements"}:
                    record.setdefault("subaccount", subaccount)
                    item["identity_key"] = _identity(key, record)
                item["record"] = record
                item["subaccount_number"] = subaccount
            surfaces[name] = result
            kind = "positions" if key == "market_positions" else key
            for item in result["items"]:
                identity = item["identity_key"]
                if identity not in merged[kind]:
                    merged[kind][identity] = dict(item)
                else:
                    existing = merged[kind][identity]
                    for source in item["source_endpoints"]:
                        if source not in existing["source_endpoints"]:
                            existing["source_endpoints"].append(source)
                    existing["last_page"] = item["last_page"]
                    existing["last_fetched_at_utc"] = item["last_fetched_at_utc"]

    records = {kind: list(items.values()) for kind, items in merged.items()}
    pagination_complete = all(not value["truncated"] for value in surfaces.values())
    # A successful inventory only proves what this API key can see. Kalshi
    # explicitly limits the response to one subaccount for restricted keys.
    scope_note = (
        "Subaccount inventory was read successfully and every returned subaccount was queried separately. "
        "The inventory endpoint may return only the locked subaccount for a restricted API key; "
        "API-key account-wide scope is not independently exposed by this endpoint."
    )
    complete = False
    return {
        "sync_id": sync_id,
        "started_at_utc": started,
        "completed_at_utc": _utc_now(),
        "cutoff": cutoff,
        "subaccount_inventory": inventory,
        "subaccount_numbers_queried": visible_numbers,
        "inventory_scope": "visible_to_authenticated_api_key_may_be_restricted",
        "surfaces": surfaces,
        "records": records,
        "coverage_complete": complete,
        "pagination_complete": pagination_complete,
        "account_scope": "discovered_subaccounts:" + ",".join(str(value) for value in visible_numbers),
        "subaccount": visible_numbers[0] if len(visible_numbers) == 1 else None,
        "scope_note": scope_note,
        "coverage_note": (
            "All live and historical order, fill, and position cursors were exhausted for every subaccount visible to this API key. "
            "Historical position coverage remains uncertified because the Kalshi position cutoff is a backfill horizon, not a guarantee of completed archive handoff. "
            + scope_note
            + (" Historical cutoff metadata was unavailable." if "cutoff_read_error" in cutoff else "")
            if pagination_complete else
            "One or more account-history endpoint paginations did not complete for the visible subaccounts; full historical coverage is not certified. " + scope_note
        ),
        "read_only": True,
        "orders_submitted": False,
        "orders_cancelled": False,
        "execution_allowed": False,
        "real_orders_sent": False,
    }

class NeonAccountHistoryStore:
    """Append-only authenticated account snapshots plus explicit ledger comparison."""

    def __init__(self, database_url, connect=None):
        if not str(database_url or "").startswith(("postgres://", "postgresql://")):
            raise ValueError("A PostgreSQL URL is required for account-history persistence")
        self.database_url = database_url
        self._connect_override = connect

    def _connect(self):
        if self._connect_override:
            return self._connect_override(self.database_url)
        import psycopg
        hostname = (urlsplit(self.database_url).hostname or "").lower()
        # Keep TLS mandatory for hosted databases; local disposable CI Postgres
        # does not enable SSL and is not used for account data.
        sslmode = "disable" if hostname in {"localhost", "127.0.0.1", "::1"} else "require"
        return psycopg.connect(self.database_url, sslmode=sslmode, connect_timeout=8)

    def ensure_schema(self):
        statements = [
            """CREATE TABLE IF NOT EXISTS kalshi_account_history_sync_runs (
                sync_id UUID PRIMARY KEY, started_at_utc TIMESTAMPTZ NOT NULL,
                completed_at_utc TIMESTAMPTZ NOT NULL, coverage_complete BOOLEAN NOT NULL,
                pagination_complete BOOLEAN NOT NULL, account_scope TEXT NOT NULL,
                scope_note TEXT NOT NULL, cutoff_json JSONB NOT NULL, surface_summary_json JSONB NOT NULL,
                reconciliation_json JSONB, created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )""",
            """CREATE TABLE IF NOT EXISTS kalshi_account_history_records (
                sync_id UUID NOT NULL REFERENCES kalshi_account_history_sync_runs(sync_id),
                record_type TEXT NOT NULL CHECK (record_type IN ('orders','fills','positions','settlements')),
                identity_key TEXT NOT NULL, raw_record_json JSONB NOT NULL,
                source_endpoints JSONB NOT NULL, provenance_json JSONB NOT NULL,
                fetched_at_utc TIMESTAMPTZ NOT NULL,
                PRIMARY KEY (sync_id, record_type, identity_key)
            )""",
            """ALTER TABLE kalshi_account_history_records
                DROP CONSTRAINT IF EXISTS kalshi_account_history_records_record_type_check""",
            """ALTER TABLE kalshi_account_history_records
                ADD CONSTRAINT kalshi_account_history_records_record_type_check
                CHECK (record_type IN ('orders','fills','positions','settlements'))""",
            """CREATE INDEX IF NOT EXISTS kalshi_account_history_records_identity_idx
                ON kalshi_account_history_records(record_type, identity_key)""",
            """CREATE OR REPLACE FUNCTION reject_kalshi_account_history_mutation()
                RETURNS trigger LANGUAGE plpgsql
                AS 'BEGIN RAISE EXCEPTION ''Kalshi account-history snapshots are append-only''; END;'""",
        ]
        with self._connect() as conn:
            for statement in statements:
                conn.execute(statement)
            for trigger_name, table_name in (
                ("kalshi_account_history_runs_immutable", "kalshi_account_history_sync_runs"),
                ("kalshi_account_history_records_immutable", "kalshi_account_history_records"),
            ):
                exists = conn.execute(
                    "SELECT 1 FROM pg_trigger WHERE tgname=%s AND NOT tgisinternal",
                    (trigger_name,),
                ).fetchone()
                if not exists:
                    conn.execute(
                        f"CREATE TRIGGER {trigger_name} BEFORE UPDATE OR DELETE ON {table_name} "
                        "FOR EACH ROW EXECUTE FUNCTION reject_kalshi_account_history_mutation()"
                    )

    def persist_and_reconcile(self, snapshot):
        self.ensure_schema()
        records = snapshot["records"]
        surface_summary = {
            name: {key: value for key, value in result.items() if key != "items"}
            for name, result in snapshot["surfaces"].items()
        }
        surface_summary["_subaccount_inventory"] = snapshot.get("subaccount_inventory", [])
        surface_summary["_subaccount_numbers_queried"] = snapshot.get("subaccount_numbers_queried", [])
        surface_summary["_inventory_scope"] = snapshot.get("inventory_scope")
        reconciliation = self._compare_existing_ledger(records)
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO kalshi_account_history_sync_runs
                   (sync_id, started_at_utc, completed_at_utc, coverage_complete,
                    pagination_complete, account_scope, scope_note, cutoff_json,
                    surface_summary_json, reconciliation_json)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb)
                   ON CONFLICT (sync_id) DO NOTHING""",
                (uuid.UUID(snapshot["sync_id"]), snapshot["started_at_utc"],
                 snapshot["completed_at_utc"], snapshot["coverage_complete"],
                 snapshot["pagination_complete"], snapshot["account_scope"],
                 snapshot["scope_note"], json.dumps(snapshot["cutoff"], default=str),
                 json.dumps(surface_summary, default=str),
                 json.dumps(reconciliation, default=str)),
            )
            for kind, rows in records.items():
                for item in rows:
                    conn.execute(
                        """INSERT INTO kalshi_account_history_records
                           (sync_id,record_type,identity_key,raw_record_json,
                            source_endpoints,provenance_json,fetched_at_utc)
                           VALUES (%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s)
                           ON CONFLICT (sync_id,record_type,identity_key) DO NOTHING""",
                        (uuid.UUID(snapshot["sync_id"]), kind, item["identity_key"],
                         json.dumps(item["record"], default=str),
                         json.dumps(item["source_endpoints"]),
                         json.dumps({
                             "first_page": item["first_page"],
                             "last_page": item["last_page"],
                             "first_fetched_at_utc": item["first_fetched_at_utc"],
                             "last_fetched_at_utc": item["last_fetched_at_utc"],
                             "sync_id": snapshot["sync_id"],
                             "account_environment": "production",
                             "account_scope": snapshot.get("account_scope", "unspecified_api_key_scope"),
                             "subaccount": item.get("subaccount_number", snapshot.get("subaccount")),
                             "subaccount_inventory_scope": snapshot.get("inventory_scope"),
                         }),
                         item["last_fetched_at_utc"]),
                    )
        return {
            "sync_id": snapshot["sync_id"],
            "coverage_complete": snapshot["coverage_complete"],
            "pagination_complete": snapshot["pagination_complete"],
            "saved": {kind: len(rows) for kind, rows in records.items()},
            "reconciliation": reconciliation,
            "ledger_written": True,
            "paper_ledger_modified": False,
            "orders_submitted": False,
            "orders_cancelled": False,
            "execution_allowed": False,
            "real_orders_sent": False,
        }

    def _compare_existing_ledger(self, records):
        """Compare by exchange IDs; never copy account records into paper tables."""
        account_orders = {
            str(item["record"].get("order_id") or item["identity_key"]): item["record"]
            for item in records["orders"]
        }
        account_fills = {
            str(item["record"].get("fill_id") or item["record"].get("trade_id") or item["identity_key"]): item["record"]
            for item in records["fills"]
        }
        with self._connect() as conn:
            ledger_orders = conn.execute(
                "SELECT exchange_order_id, ticker, side, action, count, filled_count, status FROM orders"
            ).fetchall()
            ledger_fills = conn.execute(
                "SELECT fill_id, exchange_order_id, ticker, side, action, count, price_cents, fee_cents, filled_at FROM fills"
            ).fetchall()
        local_orders = {str(row[0]): row for row in ledger_orders if row[0]}
        local_fills = {str(row[0]): row for row in ledger_fills}
        order_matches = sorted(set(account_orders) & set(local_orders))
        fill_matches = sorted(set(account_fills) & set(local_fills))
        order_missing = sorted(set(account_orders) - set(local_orders))
        fill_missing = sorted(set(account_fills) - set(local_fills))
        ledger_order_only = sorted(set(local_orders) - set(account_orders))
        ledger_fill_only = sorted(set(local_fills) - set(account_fills))
        order_mismatches = []
        for order_id in order_matches:
            actual = account_orders[order_id]
            local = local_orders[order_id]
            checks = {
                "ticker": str(actual.get("ticker") or actual.get("market_ticker") or "") == str(local[1] or ""),
                "side": str(actual.get("side") or "") == str(local[2] or ""),
                "action": str(actual.get("action") or "") == str(local[3] or ""),
                "count": _same_number(actual.get("count_fp", actual.get("count", "")), local[4]),
            }
            if not all(checks.values()):
                order_mismatches.append({"exchange_order_id": order_id, "checks": checks})
        fill_mismatches = []
        for fill_id in fill_matches:
            actual = account_fills[fill_id]
            local = local_fills[fill_id]
            checks = {
                "exchange_order_id": str(actual.get("order_id") or "") == str(local[1] or ""),
                "ticker": str(actual.get("ticker") or actual.get("market_ticker") or "") == str(local[2] or ""),
                "side": str(actual.get("side") or "") == str(local[3] or ""),
                "action": str(actual.get("action") or "") == str(local[4] or ""),
                "count": _same_number(actual.get("count_fp", actual.get("count", "")), local[5]),
            }
            if not all(checks.values()):
                fill_mismatches.append({"fill_id": fill_id, "checks": checks})
        has_unmatched = bool(order_missing or fill_missing or ledger_order_only or ledger_fill_only)
        has_mismatches = bool(order_mismatches or fill_mismatches)
        reconciliation_status = (
            "MATCHED_WITH_DIFFERENCES" if has_mismatches
            else "UNMATCHED_RECORDS" if has_unmatched
            else "RECONCILED_BY_ID"
        )
        return {
            "status": reconciliation_status,
            "account_order_count": len(account_orders),
            "account_fill_count": len(account_fills),
            "account_position_count": len(records["positions"]),
            "ledger_order_count": len(local_orders),
            "ledger_fill_count": len(local_fills),
            "matched_order_ids": order_matches,
            "matched_fill_ids": fill_matches,
            "account_orders_not_in_ledger": order_missing,
            "account_fills_not_in_ledger": fill_missing,
            "ledger_orders_not_in_account_snapshot": ledger_order_only,
            "ledger_fills_not_in_account_snapshot": ledger_fill_only,
            "order_field_mismatches": order_mismatches,
            "fill_field_mismatches": fill_mismatches,
            "position_reconciliation": "POSITIONS_CAPTURED_SEPARATELY_NO_EXISTING_ACCOUNT_POSITION_TABLE",
            "paper_ledger_touched": False,
            "note": "The existing orders/fills tables are compared read-only by exchange IDs. Actual account records are stored only in kalshi_account_history_records.",
        }


def run_account_history_sync(private_get, database_url=None, store=None):
    snapshot = collect_authenticated_history(private_get)
    database_url = database_url or os.environ.get("LIVE_RISK_DB", "").strip()
    if store is None:
        store = NeonAccountHistoryStore(database_url)
    result = store.persist_and_reconcile(snapshot)
    result.update({
        "surface_summary": {
            name: {key: value for key, value in item.items() if key != "items"}
            for name, item in snapshot["surfaces"].items()
        },
        "cutoff": snapshot["cutoff"],
        "coverage_note": snapshot["coverage_note"],
        "pagination_complete": snapshot["pagination_complete"],
        "account_scope": snapshot["account_scope"],
        "subaccount_numbers_queried": snapshot.get("subaccount_numbers_queried", []),
        "inventory_scope": snapshot.get("inventory_scope"),
    })
    return result


def start_account_history_collector(private_get, database_url=None, interval_seconds=21600):
    """Start a six-hour read-only historical backfill/reconciliation worker."""
    if not (database_url or os.environ.get("LIVE_RISK_DB", "")).startswith(("postgres://", "postgresql://")):
        return None

    def worker():
        while True:
            try:
                result = run_account_history_sync(private_get, database_url)
                print("kalshi_account_history_sync", json.dumps(result, default=str), flush=True)
            except Exception as exc:
                print("kalshi_account_history_sync_error", type(exc).__name__, flush=True)
            time.sleep(max(900, int(interval_seconds)))

    import threading
    thread = threading.Thread(target=worker, name="kalshi-account-history-sync", daemon=True)
    thread.start()
    return thread
