# Handoff: B3 paper copy trading

## Delivered

- Isolated copy-trading database and idempotent migration.
- Conservative risk engine with Wilson-adjusted win rate, expected value, score and capped sizing.
- Authenticated MT5 signal webhook with replay protection.
- Session-authenticated manual workflow and React panel at `/copy-trading`.
- Local-account access without requiring an unrelated supported broker login.
- Telegram notification adapter, human approval, paper fill, simulated close, PnL and audit trail.
- Per-user kill switch and structural fail-closed guard against live execution.
- MT5 observer bridge and mock signal fixture.
- Backend regression tests and CI inclusion.

## Verification commands

```bash
uv run ruff check services/copy_trading_risk.py services/copy_trading_service.py \
  services/copy_trading_notifier.py database/copy_trading_db.py \
  blueprints/copy_trading.py test/test_copy_trading.py upgrade/migrate_copy_trading.py
uv run pytest test/test_copy_trading.py -q
cd frontend && npm ci && npm run build
```

## Deployment checklist

1. Copy the `COPY_TRADING_*` settings from `.sample.env` to the private `.env`.
2. Generate a new webhook token of at least 32 characters.
3. Set `COPY_TRADING_OWNER_USER` to the intended existing OpenAlgo user.
4. Leave `COPY_TRADING_PAPER_ONLY=TRUE`.
5. Run `uv run upgrade/migrate_copy_trading.py` and build or redeploy the frontend.
6. Sign in to the local OpenAlgo account; a broker connection is not required for this panel.
7. Link Telegram to the owner user if alerts are wanted.
8. Send `integrations/mt5/mock_signal.json`, approve it, close it and verify PnL/audit history.
9. Enable the MT5 bridge only after adding the endpoint to MT5's WebRequest allowlist.

## Explicit blockers

- No real Genial or MT5 order execution is implemented.
- No broker credentials were added or requested.
- A future live adapter requires official Genial documentation, sandbox credentials, conformance
  tests, resource-leak testing and a separate security review. It must not replace this paper broker
  behind a configuration toggle.
