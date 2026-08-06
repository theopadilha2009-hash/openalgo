# Paper-only copy trading for B3

This module receives a source signal, evaluates it conservatively, asks for human approval,
creates a simulated fill, tracks a simulated exit and keeps an append-only audit trail. It does
not implement a Genial broker adapter and has no code path to live order services.

## Safety contract

- `COPY_TRADING_PAPER_ONLY` must remain `TRUE`. Setting it to false disables the feature; it does
  not unlock live execution.
- Approval inserts a local ID prefixed with `PAPER-` in `copy_trading.db`.
- The feature has no imports from `services.place_order_service`, broker plugins or MT5 trading
  functions.
- The per-user kill switch blocks ingestion and approval. Closing an already-open paper position
  remains possible.
- A signal producer cannot choose capital, risk percentage, allocation cap or acceptance score.
  Those limits are server-owned environment settings.
- Source events are unique by owner, source and external event ID. Replays return the existing
  signal instead of creating a second order.

The OpenAlgo Action Center is intentionally not reused. Its approval flow is designed to execute
through the configured broker, while this workflow must remain structurally paper-only.

## Flow

```text
MT5 or manual signal
        |
        v
validation -> Wilson-adjusted win rate -> score -> position size
        |                                      |
        | blocked                              | eligible
        v                                      v
  audit history                         Telegram + approval
                                                   |
                                      approve -----+----- reject
                                         |                  |
                                         v                  v
                                  PAPER simulated fill   audit history
                                         |
                                         v
                                  simulated close + PnL
                                         |
                                         v
                                  append-only history
```

## Configuration

Copy the keys from `.sample.env` into `.env`. Generate a webhook token locally; do not commit it:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Required for MT5 ingestion:

- `COPY_TRADING_OWNER_USER`: an existing OpenAlgo username.
- `COPY_TRADING_WEBHOOK_TOKEN`: at least 32 characters.

Risk policy defaults:

| Setting | Default | Meaning |
| --- | ---: | --- |
| `COPY_TRADING_CAPITAL_BRL` | 100000 | Paper capital used only for sizing |
| `COPY_TRADING_RISK_PER_TRADE_PCT` | 0.50 | Maximum stop-loss budget |
| `COPY_TRADING_MAX_ALLOCATION_PCT` | 10 | Maximum notional allocation |
| `COPY_TRADING_MIN_SAMPLE_SIZE` | 30 | Minimum source observations |
| `COPY_TRADING_MIN_SCORE` | 60 | Minimum conservative score |

The score combines the Wilson lower confidence bound for observed win rate, risk/reward and sample
coverage. A candidate must also have positive confidence-adjusted expected value. Quantity is the
lower of the stop-risk limit and the notional allocation limit.

## Start and migrate

```bash
uv sync
uv run upgrade/migrate_copy_trading.py
cd frontend && npm ci && npm run build && cd ..
uv run app.py
```

Docker builds the React frontend in its existing Node build stage. The named `/app/db` volume also
persists `copy_trading.db`; no additional container volume is needed.

Open `/copy-trading` after authenticating the local OpenAlgo account. A broker login is not required
for this page, which allows a Genial/MT5 operator to use it without connecting an unrelated broker.
Link the same OpenAlgo username to Telegram if approval alerts should be delivered. Telegram I/O is
queued on OpenAlgo's existing bounded worker pool, so a slow Telegram API cannot delay signal
ingestion or state transitions. The linked account can operate the isolated workflow with `/paper`,
`/paperapprove <id>`, `/paperreject <id> <reason>` and `/paperclose <id> <exit_price>`. These commands
call only the paper service and never the broker SDK.

## MT5 bridge

`integrations/mt5/CopyTradingSignalBridge.mq5` only observes source-account entry deals and posts
signals. It contains no `OrderSend` or other trade execution call. Its default is disabled.

1. Add the OpenAlgo origin to MT5 under Tools, Options, Expert Advisors, allowed WebRequest URLs.
2. Compile and attach the expert advisor to the source account.
3. Set the endpoint, token, source statistics and finally `BridgeEnabled=true`.
4. Confirm the signal in the OpenAlgo panel before any simulated fill is created.

MQL5 does not guarantee the arrival order of trade transactions and its transaction queue is
bounded. The bridge therefore only copies the deal ID into a fixed queue inside
`OnTradeTransaction`; the timer persists, resolves and sends it later. A deal remains at the queue
head until the backend accepts it. Transient failures use bounded exponential backoff, queue state
survives terminal restarts in MT5's common file sandbox, and exhausted/permanently invalid events go
to an account-specific dead-letter CSV for manual reconciliation. Backend idempotency absorbs replay.
`WebRequest` is synchronous, requires an allowlisted URL and is unavailable in the MT5 Strategy
Tester. See the official [OnTradeTransaction](https://www.mql5.com/en/docs/event_handlers/ontradetransaction)
and [WebRequest](https://www.mql5.com/en/docs/network/webrequest) documentation.

## Webhook contract

Request:

```http
POST /copy-trading/webhook/signal
Content-Type: application/json
X-Copy-Trading-Token: <secret>
```

Use `integrations/mt5/mock_signal.json` as a local fixture. `observed_win_rate` is a decimal from 0
through 1, not a percentage from 0 through 100. BUY requires `stop_loss < entry_price <
take_profit`; SELL requires the reverse geometry.

Responses are `201` for a new signal and `200` for an idempotent replay. Authentication failure is
`401`, invalid input is `400`, kill switch is `423`, and incomplete server configuration is `503`.
The endpoint requires JSON, rejects bodies above 16 KiB and verifies that the configured owner is an
existing OpenAlgo account. Use HTTPS whenever MT5 and OpenAlgo are not on the same trusted machine.

## Operations and recovery

- Back up `db/copy_trading.db` with the rest of the OpenAlgo database directory.
- Inspect `Terminal/Common/Files/OpenAlgoCopyTrading/dead-letter-<account>.csv` after any bridge
  retry exhaustion or queue-full warning, then reconcile those deal IDs manually.
- The migration is additive and idempotent. It creates or verifies four tables and can be rerun.
- Audit rows are never updated or deleted through the API.
- The overview endpoint returns at most 100 signals and 100 audit rows, so request memory remains
  bounded.
- SQLite uses the shared engine factory with `NullPool`; request teardown removes the scoped
  session.
- Docker Compose publishes HTTP and WebSocket ports on `127.0.0.1` by default. Set
  `DOCKER_BIND_ADDRESS=0.0.0.0` only when a firewall or authenticated TLS reverse proxy protects the
  host.

Genial live execution remains an explicit blocker. It requires official API documentation, a test
environment, credential handling and broker conformance tests before any separately reviewed live
adapter can exist.
