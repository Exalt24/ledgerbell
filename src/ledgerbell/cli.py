"""Command line: run a routine, check status, pull the kill switch, build the dashboard, start the stand-in."""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from . import config as cfgmod
from . import backtest, dashboard, fleet, heartbeat, options, standin
from .agent import ClaudeCodeRunner
from .alpaca import AlpacaError
from .desk import Desk, clear_global_kill, kill_all
from .marketdata import ProviderError
from .routines import ROUTINES, run, run_all


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ledgerbell", description=__doc__)
    p.add_argument("--config", default="config.toml", help="path to the TOML settings file")
    sub = p.add_subparsers(dest="cmd", required=True)
    acct = "with several [[accounts]]: only this account (by name)"
    r = sub.add_parser("run", help="run one scheduled routine (on every account when the config has [[accounts]])")
    r.add_argument("routine", choices=ROUTINES)
    r.add_argument("--no-model", action="store_true", help="skip the Claude Code research step")
    r.add_argument("--account", help=acct)
    sub.add_parser("accounts", help="one row per account: mode, equity, positions, day change against yesterday's close, kill switch, last routine")
    st = sub.add_parser("status", help="print the account, positions and kill switch state")
    st.add_argument("--account", help=acct)
    k = sub.add_parser("kill", help="engage the kill switch: cancel orders, close positions, block trading (with several accounts: all of them)")
    k.add_argument("--reason", default="manual kill")
    k.add_argument("--account", help="with several [[accounts]]: kill only this account")
    u = sub.add_parser("unkill", help="clear the kill switch (a person decides this, nothing else does)")
    u.add_argument("--yes", action="store_true", help="required: confirms a person is clearing it")
    u.add_argument("--account", help="with several [[accounts]]: clear this account's own kill instead of the global one")
    d = sub.add_parser("dashboard", help="write the HTML dashboard (one page for every account when the config has [[accounts]])")
    d.add_argument("--out", default="state/dashboard.html")
    o = sub.add_parser("options", help="list option contracts for a symbol with price, implied volatility and greeks (read only)")
    o.add_argument("symbol")
    o.add_argument("--right", choices=("call", "put"))
    o.add_argument("--rows", type=int, default=12, help="how many contracts to print")
    o.add_argument("--account", help=acct)
    q = sub.add_parser("quote", help="latest price from the configured market data provider")
    q.add_argument("symbol")
    q.add_argument("--account", help=acct)
    h = sub.add_parser("heartbeat", help="write the status file for the Netlify status function (no broker keys needed, no account figures in it)")
    h.add_argument("--out", default="netlify/site/status.json")
    b = sub.add_parser("backtest", help="replay the example rule over Alpaca's saved daily bars through the risk gateway (read only)")
    b.add_argument("--symbols", nargs="+", help="symbols to replay, default is the configured watchlist")
    b.add_argument("--days", type=int, default=500, help="how many trading days of history to replay")
    b.add_argument("--equity", type=float, default=100_000.0, help="starting equity for the replay")
    b.add_argument("--trades", action="store_true", help="also print every trade")
    b.add_argument("--account", help=acct)
    s = sub.add_parser("standin", help="start the local stand-in Alpaca server")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--demo-accounts", action="store_true", help="serve three separate made-up accounts, one per key id")
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.cmd == "standin":
        standin.serve_forever(args.port, args.demo_accounts)
        return 0
    if args.cmd == "heartbeat":
        try:
            beat = heartbeat.write(cfgmod.load(args.config), Path(args.out))
        except (cfgmod.ConfigError, OSError) as exc:
            print(f"config problem: {exc}", file=sys.stderr)
            return 2
        print(f"wrote {args.out}: last event {beat['last_event_at']}, kill switch {'engaged' if beat['kill_engaged'] else 'off'}")
        return 0
    try:
        cfg = cfgmod.load(args.config)
        members = fleet.build_fleet(cfg)
    except (cfgmod.ConfigError, OSError) as exc:
        print(f"config problem: {exc}", file=sys.stderr)
        return 2
    if getattr(args, "account", None) and not cfg.accounts:
        print("config problem: --account needs [[accounts]] tables in the config", file=sys.stderr)
        return 2
    try:
        if args.cmd == "accounts":
            return _accounts(members)
        if cfg.accounts:
            return _command_multi(args, cfg, members)
        assert members[0].desk is not None  # one account: build_fleet raised instead of returning a member with no desk
        return _command(args, cfg, members[0].desk)
    except (AlpacaError, ProviderError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


# -- several accounts --------------------------------------------------------------------------------------------------


def _chosen(members: list[fleet.Member], name: str | None) -> list[fleet.Member] | None:
    """Every member, or the one named. None when no account has that name."""
    if not name:
        return members
    picked = [m for m in members if m.name.lower() == name.lower()]
    return picked or None


def _accounts(members: list[fleet.Member]) -> int:
    """The combined view: one row per account and a total, read only."""
    views = [fleet.snapshot(m, events=0) for m in members]
    header = ("account", "mode", "equity", "positions", "day P&L vs yesterday's close", "kill switch", "last routine")
    rows = []
    for v in views:
        kill = "off" if not v.kill else "ENGAGED" + (" (global)" if v.kill_scope == "global" else "")
        last = f"{v.last[0]} {v.last[1]}" if v.last else "none yet"
        if v.account is None:
            rows.append((v.name, v.mode, "unreachable", "-", "-", kill, last))
        else:
            a = v.account
            rows.append((v.name, v.mode, f"{a.equity:,.2f}", str(len(v.positions)), f"{a.day_pl:+,.2f} ({a.day_pl_pct:+.2f}%)", kill, last))
    shown = [v for v in views if v.account is not None]
    if len(views) > 1 and shown:
        eq, was = sum(v.account.equity for v in shown), sum(v.account.last_equity for v in shown)
        pct = 0.0 if was <= 0 else 100.0 * (eq - was) / was
        rows.append(("total", "", f"{eq:,.2f}", str(sum(len(v.positions) for v in shown)), f"{eq - was:+,.2f} ({pct:+.2f}%)", "", ""))
    widths = [max(len(str(r[i])) for r in [header, *rows]) for i in range(len(header))]
    for r in [header, *rows]:
        print("  ".join(str(c).ljust(w) for c, w in zip(r, widths, strict=True)).rstrip())
    for v in views:
        if v.error:
            print(f"{v.name}: {v.error}")
    return 1 if any(v.error for v in views) else 0


def _command_multi(args: argparse.Namespace, cfg: cfgmod.Config, members: list[fleet.Member]) -> int:
    chosen = _chosen(members, getattr(args, "account", None))
    if chosen is None:
        print(f"no account named {args.account!r}; the accounts are {', '.join(m.name for m in members)}", file=sys.stderr)
        return 2
    desks = fleet.desks_of(chosen)
    if args.cmd == "run":
        runs = run_all(args.routine, desks, runner=None if args.no_model else ClaudeCodeRunner())
        for r in runs:
            if r.result:
                print(f"[{r.account}] {r.result.routine}: {r.result.status}: {r.result.summary}")
                for line in r.result.lines:
                    print(f"  {line}")
            else:
                print(f"[{r.account}] {args.routine}: crashed: {r.error}")
        for m in chosen:
            if m.desk is None:
                print(f"[{m.name}] not run: {m.error}")
        if desks and desks[0].global_kill_engaged():
            print(f"global kill switch engaged: {desks[0].kill_info()['reason']}")
        if any(r.result is None for r in runs) or any(m.desk is None for m in chosen):
            return 1
        return 3 if runs and all(r.result.status == "skipped" for r in runs if r.result) else 0
    if args.cmd == "status":
        for m in chosen:
            print(f"[{m.name}]")
            if m.desk is None:
                print(f"  not available: {m.error}")
                continue
            a = m.desk.client.account()
            print(f"  equity {a.equity:.2f}  day {a.day_pl:+.2f} ({a.day_pl_pct:+.2f}%)  cash {a.cash:.2f}")
            for p in m.desk.client.positions():
                print(f"    {p.symbol} {p.qty} @ {p.avg_entry_price:.2f}  now {p.current_price:.2f}  {p.unrealized_plpc * 100:+.2f}%")
            info = m.desk.kill_info()
            print(f"  kill switch: {'ENGAGED, ' + info['reason'] if info else 'off'}")
        return 0
    if args.cmd == "kill":
        if args.account:
            if chosen[0].desk is None:
                print(f"[{chosen[0].name}] not available: {chosen[0].error}", file=sys.stderr)
                return 1
            results = [{"account": chosen[0].name, **chosen[0].desk.engage_kill(args.reason)}]
        else:
            results = kill_all(desks, args.reason)
            if not desks:  # no account has keys: nothing can be flattened, but trading is still blocked once keys are set
                flag = members[0].cfg.global_kill_file
                flag.parent.mkdir(parents=True, exist_ok=True)
                flag.write_text(json.dumps({"reason": args.reason, "at": datetime.now(UTC).isoformat(timespec="seconds")}), encoding="utf-8")
        for res in results:
            print(f"[{res['account']}] kill switch engaged" + (f", with problems: {res['problems']}" if res["problems"] else ""))
        unreached = [m for m in chosen if m.desk is None]
        for m in unreached:
            print(f"[{m.name}] could not be flattened, it has no keys: {m.error}", file=sys.stderr)
        return 1 if unreached or any(res["problems"] for res in results) else 0
    if args.cmd == "unkill":
        if not args.yes:
            print("refused: pass --yes to confirm a person is clearing the kill switch", file=sys.stderr)
            return 2
        if args.account:
            cleared = chosen[0].desk is not None and chosen[0].desk.clear_kill()
            print(f"[{chosen[0].name}] " + ("kill switch cleared" if cleared else "its own kill switch was not engaged"))
            return 0
        print("global kill switch cleared" if clear_global_kill(desks) else "global kill switch was not engaged")
        still = [d.cfg.account_name for d in desks if d.account_kill_engaged()]
        if still:
            print(f"still killed on their own: {', '.join(still)} (ledgerbell unkill --yes --account NAME)")
        return 0
    if args.cmd == "dashboard":
        html = dashboard.render_many([fleet.snapshot(m) for m in members])
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(html, encoding="utf-8")
        print(f"wrote {out}")
        return 0
    # options, quote and backtest read one account: the one named, else the first that is available
    member = next((m for m in chosen if m.desk is not None), None)
    if member is None or member.desk is None:
        print("no account is available: " + "; ".join(m.error for m in chosen), file=sys.stderr)
        return 1
    return _command(args, member.cfg, member.desk)


def _command(args: argparse.Namespace, cfg: cfgmod.Config, desk: Desk) -> int:
    if args.cmd == "run":
        result = run(args.routine, desk, runner=None if args.no_model else ClaudeCodeRunner())
        print(f"{result.routine}: {result.status}: {result.summary}")
        for line in result.lines:
            print(f"  {line}")
        return 3 if result.status == "skipped" else 0
    if args.cmd == "status":
        a = desk.client.account()
        print(f"equity {a.equity:.2f}  day {a.day_pl:+.2f} ({a.day_pl_pct:+.2f}%)  cash {a.cash:.2f}")
        for p in desk.client.positions():
            print(f"  {p.symbol} {p.qty} @ {p.avg_entry_price:.2f}  now {p.current_price:.2f}  {p.unrealized_plpc * 100:+.2f}%")
        info = desk.kill_info()
        print(f"kill switch: {'ENGAGED, ' + info['reason'] if info else 'off'}")
        return 0
    if args.cmd == "kill":
        info = desk.engage_kill(args.reason)
        print("kill switch engaged" + (f", with problems: {info['problems']}" if info["problems"] else ""))
        return 1 if info["problems"] else 0
    if args.cmd == "unkill":
        if not args.yes:
            print("refused: pass --yes to confirm a person is clearing the kill switch", file=sys.stderr)
            return 2
        print("kill switch cleared" if desk.clear_kill() else "kill switch was not engaged")
        return 0
    if args.cmd == "quote":
        quote = desk.data.quote(args.symbol.upper())
        change = "" if quote.change_pct is None else f"  ({quote.change_pct:+.2f}% on the previous close {quote.prev_close})"
        print(f"{quote.symbol} {quote.price} from {quote.source}{change}")
        return 0
    if args.cmd == "options":
        symbol = args.symbol.upper()
        today = datetime.now(UTC).date()
        spot = float(desk.client.latest_trade(symbol)["p"])
        rows = options.chain(desk.client, symbol, today, cfg.options, spot=spot, right=args.right)
        lo, hi = options.expiry_window(today, cfg.options)
        print(f"{symbol} last {spot:.2f}; {len(rows)} tradable contracts expiring {lo} to {hi}, strikes within 10 percent; feed {cfg.options.feed}")
        for contract, snap in rows[: args.rows]:
            print("  " + options.describe(contract, snap))
        return 0
    if args.cmd == "backtest":
        symbols = [x.upper() for x in args.symbols] if args.symbols else list(cfg.strategy.watchlist)
        bars = desk.data.daily_bars(symbols, limit=args.days)
        result = backtest.run(bars, cfg.risk, dataclasses.replace(cfg.strategy, watchlist=tuple(symbols)), args.equity)
        print(backtest.report(result, symbols))
        if args.trades:
            for t in result.trades:
                print(
                    f"  {t.symbol} {t.qty} shares, in {t.entry_date} at {t.entry_price:.2f}, "
                    f"out {t.exit_date} at {t.exit_price:.2f} ({t.exit_reason}), {t.pnl_pct:+.2f}%"
                )
        return 0
    if args.cmd == "dashboard":
        html = dashboard.render(desk.client.account(), desk.client.positions(), desk.ledger.read(limit=40), desk.kill_info())
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(html, encoding="utf-8")
        print(f"wrote {out}")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
