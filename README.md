# ledgerbell

[![CI](https://github.com/Exalt24/ledgerbell/actions/workflows/ci.yml/badge.svg)](https://github.com/Exalt24/ledgerbell/actions/workflows/ci.yml)

Scheduled paper-trading routines for Alpaca with alerts, a dashboard and risk rules the code cannot skip.

![A terminal replay of one made-up trading day: three entries with stops, then the market drops 40 percent, the daily loss limit engages the kill switch and the next open is refused](docs/demo.gif)

*A replay of the real output of `python scripts/demo.py`, captured in [docs/demo-captured.txt](docs/demo-captured.txt): three entries with stops, a 40 percent overnight drop, the kill switch engaged and the next open refused. It runs against the local test server on made-up prices.*

## What it is and why it exists

Someone who wants an AI-assisted trading system starts with paper money, and the first thing that can go wrong is the bot, not the market. A model that suggests a 10,000 share order, a rerun that sends the same order twice, a crashed script with a stop that was never placed. ledgerbell is the small, boring part that makes those cases impossible to reach: one gateway every order passes through, five scheduled routines, and a log line for everything.

The owner sets the strategy. The example rule in `strategy.py` (buy above the 20 day average, sell below it) only shows where theirs plugs in and makes no claim about returns.

**Backtest.** `ledgerbell backtest` replays that rule over saved daily bars through the same risk gateway: a decision on a close fills at the next open, a stop fills at the stop or at the open on a gap. Two years of five large symbols ([captured](docs/backtest-run-captured.txt)) gave +1.56 percent, a Sharpe ratio of 0.56 and a worst drawdown of 1.81 percent against +12.30 percent for holding them: the rule is a placeholder and the replay does not flatter it.

## What it does

```mermaid
flowchart LR
  C[cron: 5 routines] --> R[routines.py]
  R --> M[Claude Code headless, no tools]
  R --> S[strategy rule]
  M -->|JSON proposals| G
  S -->|proposals| G[Desk.execute: risk rules, stop, ledger]
  G -->|OTO order with stop| A[Alpaca REST, paper only]
  R --> L[(ledger.jsonl)]
  R --> N[email and text alerts]
  L --> D[dashboard.html]
  K[kill switch: KILL file] --> G
```

| Routine | When (New York, weekdays) | What it does |
|---|---|---|
| premarket | 08:00 | Reads account, positions and daily bars, asks the model for a briefing and suggested orders, saves the day's plan, alerts |
| open | 09:35 | Runs the daily loss check, sends the plan and the rule's orders through the risk rules, audits stops, alerts |
| midday | 12:00 | Loss check, places any missing stop, warns on a position halfway to its stop |
| eod | 16:15 | Day recap with orders sent and refused, rewrites the dashboard, alerts |
| weekly | Friday 18:00 | Counts a week of ledger events, lists recent refusals, writes a report file, alerts |

The hard rules, all in `risk.py` as pure functions:

* Max position size: one symbol holds at most `max_position_pct` of equity, counting what is already held. An order that is too big is cut down, one with no room is refused.
* Max open positions, no short selling, and only symbols on the watchlist.
* Daily loss limit: equity down `daily_loss_limit_pct` against yesterday's close refuses new buys and flattens the account.
* Stop loss: every entry is an Alpaca OTO order, so the stop lives at the broker and survives this program crashing. The midday audit places a stop on any position that has none, and closes one that is already past it.
* Kill switch: a `KILL` file. Engaging it writes the file first, then cancels all orders and closes all positions, then alerts. Nothing trades until a person runs `ledgerbell unkill --yes`.
* Reruns are safe: order ids are built from the routine, the date, the symbol and the side, and `client_order_id` is documented as a unique identifier, so a second run of the same routine cannot place the order twice.

Every order from the example rule or the model goes through `Desk.execute`, the only place an order endpoint is called.

## Options, more price feeds, text alerts and a run log

**Options leg** (off until `[options] enabled = true`). One shape of option order can leave the program: a single leg long call or put bought to open, with a premium cap (1 percent of equity), an expiry window (7 to 45 days) and a stop on the premium (50 percent under the entry). Anything else is refused with a named reason before the broker is called. Alpaca lists no OTO class for options, so the stop is sent once the entry has filled and the open and midday audits cover a miss. Details: [docs/OPTIONS.md](docs/OPTIONS.md).

**More market data providers.** `[market_data] provider` can be `finnhub` (latest price from its free `/quote`, key in `FINNHUB_API_KEY`; the free key has no daily candles, so bars still come from Alpaca and the ledger records it) or `polygon` (now Massive; key as `Authorization: Bearer`, a 429 or a 5xx retried twice).

**Text message alerts and the run log.** `sms_to` and `sms_from` in `[alerts]` send each alert through Twilio; a channel that fails is named in the alert problems list and never stops a routine. `[airtable] enabled = true` appends one row per routine run (`python scripts/airtable_setup.py` makes the table). Details: [docs/INTEGRATIONS.md](docs/INTEGRATIONS.md).

**What ran for real** ([options only](docs/options-paper-run-captured.txt), [all together](docs/real-run-captured.txt)), on the paper account during market hours: one SPY contract bought at 7.16 with its stop at 3.54 accepted, a second refused by the premium cap, then the four routines with Finnhub and Airtable on and `kill` flattening the account. The real run also found a bug the stand-in had hidden (the midday scan used the share stop for an option), fixed with a test.

## Several accounts

One install can run several Alpaca paper accounts, each under its own risk rules. An `[[accounts]]` table gives an account a name, the NAMES of the two environment variables that hold its keys (never the keys) and optional overrides of `max_position_pct`, `max_open_positions`, `daily_loss_limit_pct` and `watchlist`:

```toml
[[accounts]]
name = "beta"
key_env = "ALPACA_BETA_KEY"
secret_env = "ALPACA_BETA_SECRET"
max_position_pct = 2.0
daily_loss_limit_pct = 1.0
```

Each account gets its own `Desk`, so every order still passes one risk gateway of its own account, with its own ledger, `KILL` file and order ids (`lb-beta-open-2026-11-09-AAPL-buy`); a global `KILL` stops every account. The five routines loop over the accounts and a crash, a refusal or a broker error in one never stops the next. An optional `[portfolio] daily_loss_limit_pct` engages the global kill when the accounts together fall past it. With no `[[accounts]]` table nothing changes: one account named `default`. `ledgerbell accounts`, from [scripts/multi_demo.py](scripts/multi_demo.py) after beta's own loss limit engaged its kill switch:

```
account  mode      equity      positions  day P&L vs yesterday's close  kill switch  last routine
alpha    stand-in  100,000.00  3          +0.00 (+0.00%)                off          midday done
beta     stand-in  244,172.00  0          -5,828.00 (-2.33%)            ENGAGED      midday done
gamma    stand-in  50,000.00   2          +0.00 (+0.00%)                off          midday done
total              394,172.00  5          -5,828.00 (-1.46%)
```

It ran against the local stand-in server with three accounts ([full run](docs/multi-account-run-captured.txt)) and then against three real Alpaca paper accounts, where killing one left the other two running ([captured](docs/real-paper-accounts-captured.txt)). Rules and limits: [docs/MULTI_ACCOUNT.md](docs/MULTI_ACCOUNT.md).

## Serverless pieces

An HTTP API (FastAPI, `src/ledgerbell/api.py`) answers "would this order pass the risk rules" and sends alerts, and runs on Modal's free plan. Alerts can also go out through Amazon SES, and a Netlify function reports whether the bot is still running. All three ran for real: the Modal endpoint answered in 4.6 s cold and about 1.1 s warm, one test alert reached a verified address through SES, and the Netlify status function answers 200. Figures: [docs/SERVERLESS.md](docs/SERVERLESS.md).

## Rust order book client

[`rust/`](rust/) holds `bookwatch`, an async Rust (Tokio) client that keeps a local order book from a websocket depth stream (snapshots, deltas, reconnects with backoff), a worker fleet on top (Protobuf over WebSockets with replay and failover, SQLite state, EIP-712 signing checked against the specification's test vector) and `delta_position`, which turns a leader's position change, a slippage cap and a book into a follower order. It was built and tested against local stand in servers written from Binance's and Polymarket's public documentation, never a live exchange or feed: 194 tests, cargo-mutants caught 239 of 491 mutants (250 did not compile, 1 equivalent survived, 1 timed out), and the median delta to best bid change was 24 to 33 microseconds over loopback on an AMD Ryzen 7 9800X3D, a timing of this code and not of a network. Details and CI: [rust/README.md](rust/README.md).

## The model step

`agent.py` runs Claude Code headless (`claude -p --tools ""`, every tool off) on a prompt with the account and ten closes per symbol, and demands strict JSON. The reply is validated (symbols on the watchlist, whole share quantities, at most five orders), re-asked once with the exact validation error, and dropped if it is still wrong. Prices come from our bars, never from the model. The model can suggest an order and cannot place one.

[Captured run with the real model](docs/demo-captured-claude.txt): the briefing and the two suggested orders are real Claude Code output on the test server's made-up prices. The risk rules then cut the 15 share SPY suggestion to 9 to fit the size limit.

## Run it

You need Python 3.11 or newer. For the real thing, also a free Alpaca paper account and its trade only API keys. The test server needs no account.

```
python -m venv .venv
.venv\Scripts\activate          # Windows;  source .venv/bin/activate on Linux and macOS
pip install -e ".[dev]"
python scripts/demo.py
```

The last line runs a whole made-up day and prints it. For your own paper account (keys come from the Alpaca dashboard; `python scripts/paper_check.py` is a harmless first run that cancels what it places):

```
cp config.example.toml config.toml
export APCA_API_KEY_ID=...  APCA_API_SECRET_KEY=...
ledgerbell run premarket
ledgerbell status
```

`deploy/crontab` schedules all five routines on the New York clock. Other commands: `ledgerbell accounts`, `ledgerbell kill --reason "..."`, `ledgerbell unkill --yes`, `ledgerbell dashboard`, `ledgerbell options SPY`, `ledgerbell quote AAPL`, `ledgerbell backtest` and `ledgerbell standin`. The options, Finnhub, Polygon, Twilio, Airtable and account settings are in `config.example.toml`, off by default. The live endpoint is refused unless the config says `mode = "live"` and `live_confirmed = true`.

## Tests

```
python -m pytest              # 375 tests, about three minutes
python scripts/mutants.py     # removes one guard at a time in a temp copy
```

The tests drive the real client over HTTP against the test server, written from Alpaca's public documentation (orders with stops, a duplicate order id, a 401, paging, stops firing on a moving tape, a broker that is down while the kill switch engages), and the command line end to end; local stand-ins cover options, Finnhub, Airtable, Polygon and Twilio. The mutation run breaks 86 guards one at a time (each risk and option rule, the exit stop, the kill file written first, the paper host check, each provider's key handling): 86 caught, 0 survived, 0 stale anchors ([output](docs/mutation-run-captured.txt), which keeps the first run where one survived and the test it led to). Seven backtest guards added since are caught too, and so are seventeen for the several account isolation ([output](docs/mutation-run-multi-account-captured.txt)).

## Run against a real Alpaca paper account

With the market closed, `scripts/paper_check.py` and the routines ran against a real Alpaca paper account ([captured output](docs/paper-run-captured.txt)): a one share entry with an attached stop queued as an OTO order, the same `client_order_id` refused a second time with a 422, then `premarket` with the real model, `open` skipping because the market was closed, and `eod`. It found a bug the test server had hidden: Alpaca's bars `start` defaults to the beginning of today, so daily bars came back empty until the client sent a start date.

## Limits

* On 2026-12-15 a stop fired at the real broker (I moved it to the market price and the broker filled it 5 seconds later with no program action) and the daily loss limit engaged the kill switch on a real paper account ([captured](docs/real-paper-accounts-captured.txt)). A scheduled run of the five routines on three paper accounts began that evening; the 60 to 90 days it is meant for are not done.
* The test server fills market orders at its own price and fires stops at the next price it is given. It does not model slippage, partial fills, fees or the market calendar, and its option chain is made up.
* Shares are whole, long only, US stocks. Options are single long calls and puts bought to open on Alpaca's free indicative feed (modified quotes, so the entry is a limit a few percent over the ask); no spreads, short or covered legs, exercise or assignment. Crypto is not covered.
* The Polygon provider ran against the live service (now called Massive) on the free plan ([captured](docs/polygon-real-run-captured.txt)); the Twilio text alert has only been run against a local stand-in written from the vendor's documentation. Polygon's free plan allows five calls a minute and a routine makes about ten, so some calls get a 429 and the routine falls back to Alpaca's bars, which the ledger records.
* Several accounts run one after another, not in parallel.
* Market holidays are handled by asking Alpaca's clock, not by a calendar here.
* The email alert is tested over a real SMTP conversation with a small local mail server (no login or TLS) and has not been sent through a hosted mail provider.
* The backtest is one run of one rule on one stretch of daily bars, with no fees and no slippage, and its Sharpe ratio uses daily equity changes, 252 days a year and a zero risk free rate. It describes the past, not what the rule will do next.
* Nothing here is investment advice.

## Next

A Notion log is next. The run log goes to Airtable today.

## Stack

Python 3.11, requests, FastAPI on Modal, boto3 with Amazon SES, a Netlify Function, pytest, ruff, GitHub Actions, Alpaca's trading and market data REST APIs (options included), Finnhub, Polygon, Twilio, Airtable, Claude Code in headless print mode, plain cron.

## License

MIT, see [LICENSE](LICENSE).
