# LIFESPAN: permanent
"""Three made-up accounts under one install, against the local stand-in server, through the real command line.

    python scripts/multi_demo.py

It starts the stand-in with three separate accounts, writes a config with three [[accounts]] tables, and drives
`ledgerbell run`, `ledgerbell accounts` and `ledgerbell kill` in this process. Keys are put in the environment under the
names the config gives; no network is used and nothing here is a real key.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

from ledgerbell import cli, standin

CONFIG = """\
[alpaca]
mode = "standin"
base_url = "{url}"
data_url = "{url}"

[paths]
state_dir = "{state}"

[portfolio]
daily_loss_limit_pct = 3.0

[[accounts]]
name = "alpha"
key_env = "ALPACA_ALPHA_KEY"
secret_env = "ALPACA_ALPHA_SECRET"

[[accounts]]
name = "beta"
key_env = "ALPACA_BETA_KEY"
secret_env = "ALPACA_BETA_SECRET"
max_position_pct = 2.0
daily_loss_limit_pct = 1.0

[[accounts]]
name = "gamma"
key_env = "ALPACA_GAMMA_KEY"
secret_env = "ALPACA_GAMMA_SECRET"
watchlist = ["SPY", "QQQ"]
"""


def say(title: str) -> None:
    print(f"\n== {title}")


def command(conf: list[str], *argv: str) -> int:
    print(f"$ ledgerbell {' '.join(argv)}")
    code = cli.main([*conf, *argv])
    print(f"(exit code {code})")
    return code


def main() -> int:
    server, _ = standin.start(accounts=standin.DEMO_ACCOUNTS)
    url = f"http://127.0.0.1:{server.server_port}"
    for name, (key, opts) in zip(("ALPHA", "BETA", "GAMMA"), standin.DEMO_ACCOUNTS.items(), strict=True):
        os.environ[f"ALPACA_{name}_KEY"], os.environ[f"ALPACA_{name}_SECRET"] = key, opts["secret"]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "config.toml"
        path.write_text(CONFIG.format(url=url, state=(Path(tmp) / "state").as_posix()), encoding="utf-8")
        conf = ["--config", str(path)]
        say("three accounts, nothing traded yet")
        command(conf, "accounts")
        say("the open routine on every account, each under its own risk rules")
        command(conf, "run", "open", "--no-model")
        command(conf, "accounts")
        say("beta's names fall 40 percent: beta's own loss limit (1 percent) engages beta's kill switch and nobody else's")
        beta = server.books["standin-key-beta"]
        beta.set_prices({s: p * 0.6 for s, p in beta.prices.items()})
        command(conf, "run", "midday", "--no-model")
        command(conf, "accounts")
        say("a global kill stops every account")
        command(conf, "kill", "--reason", "demo: stop everything")
        command(conf, "accounts")
        say("the next open is refused on every account while the global kill is on")
        command(conf, "run", "open", "--no-model")
    server.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
