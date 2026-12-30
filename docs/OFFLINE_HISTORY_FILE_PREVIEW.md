# Offline historical-file preview

This feature is intentionally separate from the authenticated account-history
collector and from the paper-trading engine.

## What it does

- Reads only a local file path explicitly supplied by the operator.
- Supports CSV, JSON arrays/objects, JSONL, and SQLite (.db, .sqlite, .sqlite3).
- Computes a SHA-256 hash of the source file and each normalized source row.
- Preserves original columns, values, and timestamp strings without guessing,
  timezone conversion, backfilling, or rewriting.
- Identifies exact duplicate rows and repeated record identifiers for manual
  review. Conflicting rows with the same identifier are flagged, not merged.
- Produces a preview report. An optional output path writes a JSON report.

## Hard safety boundary

The preview module has no HTTP client, Kalshi API integration, Neon connection,
database writer, trading adapter, or app startup hook. SQLite is opened with
read-only and immutable flags. It does not scan directories or search for files.
It never activates kalshi_account_history_sync.py.

The --domain value is only a provenance label. account_history and paper_ledger
records remain separate; no automatic cross-domain matching or ledger import is
performed. A preview is not proof that an export is complete.

## Usage

Run locally in the repository:

    python offline_history_import.py --input /path/to/user-export.csv --domain account_history
    python offline_history_import.py --input /path/to/local-paper.sqlite3 --domain paper_ledger --output ./preview.json
    python offline_history_import.py --input /path/to/export.json --output ./preview.json
    python offline_history_import.py --input /path/to/archive.sqlite3 --table fills

Do not place private exports in GitHub. Run the preview on the user's own local
copy and share only the resulting summary or the specific records needed for
analysis. No preview output is uploaded automatically.

## Not included

- No automatic file discovery, watcher, upload endpoint, or cloud-folder scan.
- No network requests, Kalshi reads, account authentication, or API key use.
- No Neon reads/writes and no insertion into actual-account or paper tables.
- No automatic deduplication, reconciliation, or backfill.
- No live or Demo order actions.

A later import into a dedicated archive requires a separate design and explicit
approval after inspecting a real user-supplied sample and confirming its schema.
