# Several accounts under one install

One ledgerbell install can run and watch several Alpaca paper accounts, each under its own risk rules. With no `[[accounts]]` table in the config nothing changes: there is one account, named `default`, keyed by `APCA_API_KEY_ID` and `APCA_API_SECRET_KEY`, with the files, order ids and output it always had.

## Config

```toml
[portfolio]                      # optional, see "The combined loss limit"
daily_loss_limit_pct = 3.0

[[accounts]]
name = "alpha"                   # letters, digits and dashes, up to 24, unique
key_env = "ALPACA_ALPHA_KEY"     # the NAME of an environment variable, never the key
secret_env = "ALPACA_ALPHA_SECRET"

[[accounts]]
name = "beta"
key_env = "ALPACA_BETA_KEY"
secret_env = "ALPACA_BETA_SECRET"
max_position_pct = 2.0           # overrides: max_position_pct, max_open_positions, daily_loss_limit_pct, watchlist
daily_loss_limit_pct = 1.0
```

A setting an account leaves out falls back to the shared `[risk]` and `[strategy]` tables. The config is checked when it loads: a key written where an environment variable name goes, a repeated name, two accounts naming the same variable, an unknown setting (a typo in an override would otherwise quietly fall back to the shared rule) and an override that breaks a risk limit are all refused with the account named. When `max_position_pct` is lowered, `entry_pct` is cut to match so the example rule never asks for more than the cap.

## What is separate per account

| | One account (`default`) | With `[[accounts]]` |
|---|---|---|
| Gateway | one `Desk` | one `Desk` per account, so every order still passes `Desk.execute` and the risk rules of its own account |
| State folder | `state/` | `state/accounts/<name>/` (ledger, plan, dashboard, weekly report) |
| Kill switch | `state/KILL` | `state/accounts/<name>/KILL`, plus `state/KILL` that stops every account |
| `client_order_id` | `lb-open-2026-11-09-AAPL-buy` | `lb-alpha-open-2026-11-09-AAPL-buy` |
| Alerts | subject as ever | subject starts with `[alpha]` once there is more than one account |
| Airtable run log | no Account column | an Account column, only when more than one account is declared |
| Keys | `APCA_*` | the two variables each table names |

Two accounts on the same Alpaca key would be one account, so a config that names the same variable twice is refused.

## Commands

* `ledgerbell run <routine>` runs the routine on every account in turn (`--account NAME` for one). A crash, a refusal or a broker error in one account is written to that account's ledger and alert and the next account still runs. The exit code is 1 if any account crashed or has no keys, 3 if every account skipped, 0 otherwise.
* `ledgerbell accounts` prints one row per account and a total: mode, equity, positions, day change against yesterday's close, kill state and the last routine with its status. An account whose broker does not answer, or whose key variables are not set, is listed as unreachable with the reason and the rest are still shown.
* `ledgerbell kill` with no `--account` engages the global kill: it writes `state/KILL` first, then flattens each account in turn; an account whose key variables are not set is named on stderr and the command exits 1 (the flag is written either way, so it stays blocked once keys are set). `kill --account NAME` stops one account. `unkill --yes` lifts the global kill and says which accounts are still killed on their own; `unkill --yes --account NAME` lifts one account's own kill.
* `ledgerbell dashboard` writes one page for every account (a summary table, then a block per account); the `eod` routine also writes it to `state/dashboard.html`. The `weekly` routine writes one `state/weekly-<date>.txt` with a section per account next to each account's own report.
* `ledgerbell heartbeat` adds an `accounts` list (name, last event time, last routine, kill state) and sets `kill_engaged` when the global kill or any account's own kill is on. It still carries no figure and no symbol.
* `ledgerbell standin --demo-accounts` serves three separate made-up accounts, one per key id.

## The combined loss limit

`[portfolio] daily_loss_limit_pct` is optional. At the `open` and `midday` routines, while the market is open, the accounts' equity is summed and compared with the sum of yesterday's closes (`risk.portfolio_loss_breached`, a pure function). If the accounts together are down at least the limit, the global kill engages and every account is flattened, even when no account reached its own limit. An account whose broker does not answer is left out of that sum. The per account loss limit works as before and engages that account's own kill.

## Tests

`tests/test_accounts.py` covers the isolation properties against the local stand-in with three accounts: a kill on one account leaves the others trading, a global kill stops all, the same symbol and side on two accounts gets two order ids (also when both sit on one broker book), a crash or an Alpaca error in one account does not stop the others, an override applies only to its account, the combined view lists every account, and a single account config keeps its old order ids and files. `scripts/mutants.py` removes each of those guards in a temp copy and a test fails for each. The run is in [mutation-run-multi-account-captured.txt](mutation-run-multi-account-captured.txt).

## Limits

* It ran against the local stand-in server with three accounts ([captured](multi-account-run-captured.txt)). Against the real Alpaca paper API it has not yet run with more than one account.
* Every account uses the same `mode`, `base_url` and market data provider from the shared config. Accounts on different brokers or hosts are not supported.
* The routines run the accounts one after another, not in parallel, so a slow broker delays the accounts after it.
* The combined loss limit looks at equity against yesterday's close at the times the `open` and `midday` routines run, not continuously. It does not look at exposure to one symbol across accounts: two accounts can each hold the maximum in the same name.
* The model step and the example rule are the same for every account except for the watchlist and risk overrides. A different strategy per account is not built.
* `options`, `quote` and `backtest` read one account (`--account NAME`, otherwise the first that has keys).
* The Airtable table needs an Account column when more than one account is declared (`python scripts/airtable_setup.py --with-account` for a new table; add the text column by hand to an existing one). That column was only exercised against the local Airtable stand-in.
