# BTC collector/watchdog reconciliation — 2026-12-31

**Verification cutoff:** 2026-12-31 03:25:05 UTC  
**Scope:** Read-only verification of the existing Render service, scheduled GitHub keepalive/recovery run, and Neon collection ledgers. No deploy, restart, configuration change, backfill, credential change, or exchange order was initiated.

## Verified service and workflow

- Render workspace: `ObeyTrea`; service: `kalshi-demo-monitor` (`srv-dcmc6iu8bjmc73fq2p2g`).
- Service remains not suspended on the Free plan. Live deployment remains `dep-dcqrmuh42hec73cl7lk0`, commit `8a3679e0611e2ff9b06aed40e056d4edc57259ec`.
- GitHub Actions keepalive run #126 completed successfully at approximately 03:20 UTC.
- Its first `/healthz` request timed out after 15 seconds (HTTP 000); the retry succeeded and the health check passed.
- Its authenticated `POST /api/btc/collect` recovery call returned `SKIPPED_OUTSIDE_SLOT_WINDOW` for scheduled slot 03:10 UTC, with slot age 641.785 seconds. This is expected fail-closed behavior for a stale slot; no historical market observation was fabricated or backfilled.
- Render logs at 03:25 UTC then confirmed successful normal scheduled collection, with no warning/error-level Render logs in the 02:30–03:30 UTC query window.

## Neon persisted collection verification

Existing `kalshi_ledger.public.btc_public_collection_runs` query for 00:00–04:00 UTC returned successful persisted batches at:

- 00:10, 00:40
- 01:40 (delayed start at 01:41:14.986; completed 01:41:15.850)
- 01:55, 02:10, 02:25, 02:40
- **03:25** (newly verified; completed 03:25:00.455)

Each listed batch had four valid venues, zero failed venues, and quality PASS. No persisted public collection run was found for 00:25, 00:55, 01:10, 01:25, 02:55, 03:10. The 03:10 recovery attempt was skipped as outside its freshness window. Do not backfill these missing observations.

At 03:25, Render emitted both:
- `independent_public_btc_collection`: success, four venues, verified venue rows and benchmark write.
- `btc_watchdog_collection_cycle` and `btc_quarter_hour_cycle`: the watchdog and quarter-hour observation cycle completed; the signal observation persisted.

Neon `btc_reference_benchmark_observations` has two near-simultaneous 03:25 rows (generated at 03:25:00.000 and 03:25:00.029 UTC), both at $50,806.29 and quality PASS. They have distinct generated timestamps and IDs; they are not exact timestamp duplicates. This is consistent with the independent collector and quarter-hour path each recording a reference snapshot. Preserve both; do not delete or collapse rows without a code/idempotency review.

Latest observed signal at cutoff: 03:25:01.446 UTC. Latest reference benchmark at cutoff: 03:25:00.029 UTC. The independent collector and signal cycle are active again at 03:25, but sustained reliability is not yet proven: verify the subsequent :40, :55, :10, and :25 scheduled batches directly in Neon.

## Live-money readiness

- The most recent recorded research validation remains `NOT_VALIDATED`: 47 chronological out-of-sample markets against 500 required, and 34 unique qualifying holdout trades against 100 required.
- The deployed app explicitly presents Production live-money trading as disabled and the readiness check as read-only. The validation implementation returns `execution_allowed: false` even when reporting research results; passing research gates alone does not authorize live orders.
- Both 03:25 collection-cycle log payloads reported `execution_allowed=false` and `real_orders_sent=false`.
- No private Kalshi account records were accessed; no real-money orders or cancellations were sent.

## Conclusion and next checks

The scheduled collector is producing new persisted data again at 03:25 UTC, and the keepalive/recovery workflow is running. The 03:10 slot was not backfilled because it was stale. The one initial keepalive health-request timeout followed by a successful retry is a latency/wake-up warning, not proof of service failure. Continue to verify subsequent scheduled batches and investigate any repeat timeouts or missed slots. Keep Production execution fail-closed until the full validation and separate operational/account readiness requirements are genuinely satisfied.
