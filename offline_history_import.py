"""Offline-only preview of user-supplied historical files.

This module has no network, exchange, Neon, or trading integration. It reads
only an explicit local path and emits a provenance report. It never imports
records into the application ledger or changes source files.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SUPPORTED_SUFFIXES = {".csv", ".json", ".jsonl", ".sqlite", ".sqlite3", ".db"}
MAX_FILE_BYTES = 512 * 1024 * 1024
MAX_RECORDS = 1_000_000
JSON_ROW_KEYS = ("records", "data", "orders", "fills", "positions", "settlements", "items")
IDENTITY_FIELDS = ("order_id", "fill_id", "trade_id", "settlement_id", "position_id", "id")


class PreviewError(ValueError):
    """The supplied file cannot be safely previewed."""


def _jsonable(value: Any) -> Any:
    if isinstance(value, bytes):
        return {"__bytes_hex__": value.hex()}
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return str(value)


def _canonical(value: Any) -> str:
    return json.dumps(_jsonable(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _extract_json_rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = None
        for key in JSON_ROW_KEYS:
            candidate = payload.get(key)
            if isinstance(candidate, list):
                rows = candidate
                break
            if isinstance(candidate, dict):
                try:
                    return _extract_json_rows(candidate)
                except PreviewError:
                    pass
        if rows is None:
            if any(k in payload for k in IDENTITY_FIELDS) or any(
                k in payload for k in ("ticker", "market_ticker", "created_at", "filled_at")
            ):
                rows = [payload]
            else:
                raise PreviewError(
                    "JSON object has no recognized record array or recognizable single record."
                )
    else:
        raise PreviewError("JSON root must be an array or object.")
    if len(rows) > MAX_RECORDS:
        raise PreviewError(f"Record limit exceeded ({MAX_RECORDS}).")
    if not all(isinstance(row, dict) for row in rows):
        raise PreviewError("Every JSON record must be an object.")
    return [_jsonable(row) for row in rows]


def _read_json(path: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if path.suffix.lower() == ".jsonl":
        rows = []
        with path.open("r", encoding="utf-8-sig") as handle:
            for line_number, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise PreviewError(f"Invalid JSONL at line {line_number}: {exc.msg}") from exc
                if not isinstance(item, dict):
                    raise PreviewError(f"JSONL line {line_number} is not an object.")
                rows.append(_jsonable(item))
                if len(rows) > MAX_RECORDS:
                    raise PreviewError(f"Record limit exceeded ({MAX_RECORDS}).")
        return rows, {"container": "jsonl"}
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PreviewError(f"Invalid JSON file: {exc}") from exc
    return _extract_json_rows(payload), {"container": "json"}


def _read_csv(path: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise PreviewError("CSV must contain a header row.")
        headers = [str(name).strip() if name is not None else "" for name in reader.fieldnames]
        if any(not name for name in headers) or len(set(headers)) != len(headers):
            raise PreviewError("CSV headers must be non-empty and unique.")
        rows = []
        for row in reader:
            rows.append({headers[i]: value for i, value in enumerate(row.values())})
            if len(rows) > MAX_RECORDS:
                raise PreviewError(f"Record limit exceeded ({MAX_RECORDS}).")
    return rows, {"container": "csv", "columns": headers}


def _read_sqlite(path: Path, selected_table: str | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    uri = path.as_uri() + "?mode=ro&immutable=1"
    connection = None
    try:
        connection = sqlite3.connect(uri, uri=True)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        tables = [
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        if selected_table and selected_table not in tables:
            raise PreviewError(f"Table {selected_table!r} not found. Available tables: {tables}")
        chosen = [selected_table] if selected_table else tables
        if not chosen:
            raise PreviewError("SQLite file contains no user tables.")
        records: list[dict[str, Any]] = []
        table_details = []
        for table_name in chosen:
            escaped = table_name.replace('"', '""')
            cursor = connection.execute(f'SELECT * FROM "{escaped}"')
            columns = [item[0] for item in cursor.description or []]
            count = 0
            for row in cursor:
                records.append({key: _jsonable(row[key]) for key in columns})
                count += 1
                if len(records) > MAX_RECORDS:
                    raise PreviewError(f"Record limit exceeded ({MAX_RECORDS}).")
            table_details.append({"table": table_name, "columns": columns, "row_count": count})
        return records, {"container": "sqlite", "tables": table_details}
    except sqlite3.DatabaseError as exc:
        raise PreviewError(f"SQLite file could not be read in read-only mode: {exc}") from exc
    finally:
        if connection is not None:
            connection.close()


def _record_kind(row: dict[str, Any], table: str | None = None) -> str:
    if table:
        return table
    keys = set(row)
    for kind, markers in (
        ("fills", {"fill_id", "trade_id", "filled_at"}),
        ("orders", {"order_id", "client_order_id"}),
        ("settlements", {"settlement_id", "settled_at", "settlement_value"}),
        ("positions", {"position_id", "position", "market_exposure"}),
    ):
        if keys.intersection(markers):
            return kind
    return "unclassified"


def _record_identity(row: dict[str, Any]) -> str | None:
    for field in IDENTITY_FIELDS:
        value = row.get(field)
        if value not in (None, ""):
            return f"{field}:{value}"
    return None


def build_preview(input_path: str | Path, *, source_domain: str = "unclassified",
                  table: str | None = None) -> dict[str, Any]:
    """Read an explicit local file and return a non-persisting audit preview."""
    path = Path(input_path).expanduser()
    if not path.exists() or not path.is_file():
        raise PreviewError("Input must be an existing regular local file.")
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise PreviewError(f"Unsupported file type {suffix!r}. Supported: {sorted(SUPPORTED_SUFFIXES)}")
    size = path.stat().st_size
    if size > MAX_FILE_BYTES:
        raise PreviewError(f"File exceeds the {MAX_FILE_BYTES // (1024 * 1024)} MiB safety limit.")
    if source_domain not in {"unclassified", "account_history", "paper_ledger"}:
        raise PreviewError("source_domain must be unclassified, account_history, or paper_ledger.")
    if table and suffix not in {".sqlite", ".sqlite3", ".db"}:
        raise PreviewError("--table is valid only for SQLite input.")

    if suffix == ".csv":
        rows, details = _read_csv(path)
    elif suffix in {".json", ".jsonl"}:
        rows, details = _read_json(path)
    else:
        rows, details = _read_sqlite(path, table)

    exact_hashes = Counter()
    identity_hashes: dict[str, set[str]] = {}
    identity_counts = Counter()
    record_summaries = []
    table_offsets = []
    offset = 0
    if details.get("container") == "sqlite":
        for info in details["tables"]:
            table_offsets.append((offset, offset + info["row_count"], info["table"]))
            offset += info["row_count"]

    for index, row in enumerate(rows, 1):
        row_hash = hashlib.sha256(_canonical(row).encode("utf-8")).hexdigest()
        exact_hashes[row_hash] += 1
        identity = _record_identity(row)
        if identity:
            identity_hashes.setdefault(identity, set()).add(row_hash)
            identity_counts[identity] += 1
        table_name = next((name for start, end, name in table_offsets if start < index <= end), None)
        record_summaries.append({
            "source_row_number": index,
            "record_type": _record_kind(row, table_name),
            "record_identity": identity,
            "source_row_sha256": row_hash,
            "original_record": row,
        })

    duplicate_exact = sum(count - 1 for count in exact_hashes.values() if count > 1)
    return {
        "report_version": 1,
        "mode": "PREVIEW_ONLY",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "source": {
            "filename": path.name,
            "sha256": _sha256_file(path),
            "size_bytes": size,
            "format": suffix.lstrip("."),
            "source_domain": source_domain,
            "read_mode": "read_only",
        },
        "container_details": details,
        "summary": {
            "records_read": len(rows),
            "record_types": dict(Counter(item["record_type"] for item in record_summaries)),
            "exact_duplicate_rows": duplicate_exact,
            "repeated_identity_groups": sum(1 for count in identity_counts.values() if count > 1),
            "identity_groups_with_conflicting_content": sum(
                1 for hashes in identity_hashes.values() if len(hashes) > 1
            ),
        },
        "records": record_summaries,
        "safety": {
            "network_access": False,
            "kalshi_access": False,
            "authenticated_sync": False,
            "neon_access": False,
            "database_writes": False,
            "paper_ledger_mutation": False,
            "trading_actions": False,
            "source_file_modified": False,
        },
        "notes": [
            "This is a local-file preview, not a certified complete account-history export.",
            "Original field values and timestamps are preserved; no timestamps are inferred or backfilled.",
            "Repeated identities are flagged for review and are not automatically merged.",
            "No records are written to Neon or the paper ledger.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Preview a user-supplied local CSV, JSON, JSONL, or SQLite file. Offline only."
    )
    parser.add_argument("--input", required=True, help="Explicit path to a local file.")
    parser.add_argument("--output", help="Optional path for a JSON preview report.")
    parser.add_argument("--table", help="SQLite table to inspect; default is all user tables.")
    parser.add_argument(
        "--domain", default="unclassified",
        choices=("unclassified", "account_history", "paper_ledger"),
        help="Label the source domain; labels do not cause records to be imported.",
    )
    args = parser.parse_args(argv)
    try:
        report = build_preview(args.input, source_domain=args.domain, table=args.table)
        rendered = json.dumps(report, indent=2, ensure_ascii=False)
        if args.output:
            output_path = Path(args.output).expanduser()
            if output_path.resolve() == Path(args.input).expanduser().resolve():
                raise PreviewError("Output report must not overwrite the source file.")
            output_path.write_text(rendered + "\n", encoding="utf-8")
        print(json.dumps({
            "mode": report["mode"],
            "source": report["source"],
            "summary": report["summary"],
            "safety": report["safety"],
            "report_written": str(Path(args.output).expanduser()) if args.output else None,
        }, indent=2))
        return 0
    except (OSError, PreviewError) as exc:
        print(f"Preview failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
