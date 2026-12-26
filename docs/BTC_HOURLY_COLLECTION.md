# Hourly BTC observation collection

The GitHub Actions workflow calls the protected Render endpoint once per hour. Render generates the independent BTC signal and persists the point-in-time snapshot to its managed PostgreSQL database using `LIVE_RISK_DB`. The workflow then checks the validation status endpoint.

## Required configuration

1. In Render, configure `APP_PASSWORD` with a strong, unique password. The app username defaults to `operator` unless `APP_USERNAME` is set.
2. Confirm `LIVE_RISK_DB` is a PostgreSQL connection URL for the database used by the bot. Never put this URL in GitHub Actions or commit it to the repository.
3. In the GitHub repository, open **Settings → Secrets and variables → Actions → New repository secret** and add:
   - `BOT_APP_USERNAME`: the Render `APP_USERNAME` value, or `operator` if unset.
   - `BOT_APP_PASSWORD`: the same value configured as Render `APP_PASSWORD`.
4. Run **Actions → Independent BTC hourly monitor → Run workflow** once. A successful run must report `observation_persisted: true`. If secrets are missing, authentication fails, or Postgres is unavailable, the workflow fails rather than claiming collection succeeded.

## Safety and limits

- The workflow only reads the prediction and validation endpoints. It never submits or cancels orders.
- The signal remains `NOT_VALIDATED`; `execution_allowed` and `real_orders_sent` must remain false.
- Observation collection does not create official settlement labels or prove a trading edge. Those require independently verified Kalshi settlement outcomes and a chronological fee/slippage-aware backtest.
- Existing risk settings are not changed by this workflow.
