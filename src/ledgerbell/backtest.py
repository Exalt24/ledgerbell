"""Replay the example rule over saved daily bars, through the same risk gateway the live routines use.

A backtest here answers one question: what would this rule have done, under these risk rules, on this history. It is
not a promise about the future and it says so in its output. The rules that keep it honest:

* No look-ahead. A decision is made on the close of day i from the bars up to and including day i, and fills at the
  open of day i + 1.
* The risk gateway decides every order. `risk.check` refuses or shrinks a proposal exactly as it does live: watchlist,
  size limit, open position limit, buying power and the daily loss limit (a day the equity is down by the limit takes no
  new buys). Entries carry the stop the gateway attaches.
* A stop is hit when the day's low reaches it. It fills at the stop, or at the open when the day gapped below it.
* Unfilled money is not invented: a buy that the next open makes unaffordable is shrunk to what the cash covers.
* No fees, no slippage and no dividends beyond what the adjusted bars hold, and the result says that too.

The module is pure functions over data: no network, no clock, so every rule has a test that breaks it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .alpaca import Account, Position
from .config import RiskRules, StrategyRules
from .risk import Proposal, check, stop_price
from .strategy import rule_proposals


@dataclass(frozen=True)
class Trade:
    symbol: str
    qty: int
    entry_date: str
    entry_price: float
    exit_date: str
    exit_price: float
    exit_reason: str  # signal, stop or end

    @property
    def pnl(self) -> float:
        return (self.exit_price - self.entry_price) * self.qty

    @property
    def pnl_pct(self) -> float:
        return 100.0 * (self.exit_price / self.entry_price - 1.0)


@dataclass
class Result:
    start_equity: float
    end_equity: float
    first_date: str
    last_date: str
    trades: list[Trade]
    curve: list[tuple[str, float]]  # (date, equity at the close)
    refused: dict[str, int] = field(default_factory=dict)  # gateway refusals by reason
    benchmark_pct: float | None = None  # equal weight buy and hold of the watchlist over the same days

    @property
    def return_pct(self) -> float:
        return 100.0 * (self.end_equity / self.start_equity - 1.0)

    @property
    def max_drawdown_pct(self) -> float:
        peak, worst = self.start_equity, 0.0
        for _, equity in self.curve:
            peak = max(peak, equity)
            worst = min(worst, 100.0 * (equity / peak - 1.0))
        return worst

    @property
    def sharpe_ratio(self) -> float | None:
        """Annualised Sharpe ratio of the daily equity changes: mean over sample standard deviation, times the square
        root of 252 trading days, with a risk free rate of zero. None when there are fewer than 5 daily changes or the
        equity never moved (no variance), because a ratio over a handful of days or a flat line says nothing."""
        points = [self.start_equity] + [equity for _, equity in self.curve]
        changes = [b / a - 1.0 for a, b in zip(points, points[1:], strict=False) if a > 0]
        if len(changes) < 5:
            return None
        mean = sum(changes) / len(changes)
        var = sum((c - mean) ** 2 for c in changes) / (len(changes) - 1)
        return None if var <= 0 else mean / math.sqrt(var) * math.sqrt(252)

    @property
    def win_rate_pct(self) -> float | None:
        return None if not self.trades else 100.0 * sum(1 for t in self.trades if t.pnl > 0) / len(self.trades)

    @property
    def avg_trade_pct(self) -> float | None:
        return None if not self.trades else sum(t.pnl_pct for t in self.trades) / len(self.trades)

    def stopped(self) -> int:
        return sum(1 for t in self.trades if t.exit_reason == "stop")


def _day(bar: dict) -> str:
    return str(bar["t"])[:10]


def run(
    bars: dict[str, list[dict]],
    risk: RiskRules,
    strategy: StrategyRules,
    start_equity: float = 100_000.0,
) -> Result:
    """Run the rule over `bars` (Alpaca's daily bar shape: t, o, h, l, c), oldest first for every symbol."""
    if start_equity <= 0:
        raise ValueError("start_equity must be positive")
    by_day: dict[str, dict[str, dict]] = {}
    for symbol, rows in bars.items():
        for row in rows:
            by_day.setdefault(_day(row), {})[symbol] = row
    days = sorted(by_day)
    if len(days) < 2:
        raise ValueError("a backtest needs at least two days of bars")

    cash = start_equity
    held: dict[str, dict] = {}  # symbol -> {qty, entry, entry_date, stop}
    history: dict[str, list[dict]] = {s: [] for s in bars}
    pending: list[Proposal] = []  # decided at yesterday's close, filled at today's open
    trades: list[Trade] = []
    curve: list[tuple[str, float]] = []
    refused: dict[str, int] = {}
    last_close: dict[str, float] = {}
    last_equity = start_equity

    def close_out(symbol: str, day: str, price: float, why: str) -> None:
        nonlocal cash
        pos = held.pop(symbol)
        cash += pos["qty"] * price
        trades.append(Trade(symbol, pos["qty"], pos["entry_date"], pos["entry"], day, price, why))

    for day in days:
        today = by_day[day]
        # 1. yesterday's decisions fill at today's open
        for order in pending:
            row = today.get(order.symbol)
            if row is None:
                continue
            fill = float(row["o"])
            if order.side == "sell" and order.symbol in held:
                close_out(order.symbol, day, fill, "signal")
            elif order.side == "buy" and order.symbol not in held:
                qty = min(order.qty, math.floor(cash / fill))
                if qty >= 1:
                    cash -= qty * fill
                    held[order.symbol] = {"qty": qty, "entry": fill, "entry_date": day, "stop": stop_price(fill, risk)}
        pending = []
        # 2. a stop is hit when the low reaches it; a gap down fills at the open
        for symbol in list(held):
            row = today.get(symbol)
            if row is not None and float(row["l"]) <= held[symbol]["stop"]:
                close_out(symbol, day, min(float(row["o"]), held[symbol]["stop"]), "stop")
        # 3. mark to the close
        for symbol, row in today.items():
            history[symbol].append(row)
            last_close[symbol] = float(row["c"])
        equity = cash + sum(p["qty"] * last_close[s] for s, p in held.items())
        curve.append((day, equity))
        # 4. decide on the close, with the gateway between the rule and the order
        positions = [
            Position(s, p["qty"], p["entry"], last_close[s], (last_close[s] - p["entry"]) * p["qty"], last_close[s] / p["entry"] - 1.0)
            for s, p in held.items()
        ]
        committed = 0.0
        queued: list[Position] = []
        for proposal in rule_proposals(history, positions, equity, risk, strategy):
            account = Account(equity, last_equity, cash - committed, max(cash - committed, 0.0), False)
            verdict = check(proposal, account, positions + queued, risk, strategy.watchlist, False)
            if not verdict.allowed:
                reason = verdict.reasons[0].split(" for ")[0] if verdict.reasons else "refused"
                refused[reason] = refused.get(reason, 0) + 1
                continue
            pending.append(Proposal(proposal.symbol, proposal.side, verdict.qty, proposal.price, proposal.reason))
            if proposal.side == "buy":
                committed += verdict.qty * proposal.price
                queued.append(Position(proposal.symbol, verdict.qty, proposal.price, proposal.price, 0.0, 0.0))
        last_equity = equity

    last_day = days[-1]
    for symbol in list(held):
        close_out(symbol, last_day, last_close[symbol], "end")
    end_equity = cash
    curve[-1] = (last_day, end_equity)
    return Result(start_equity, end_equity, days[0], last_day, trades, curve, refused, _benchmark(bars, strategy.watchlist))


def _benchmark(bars: dict[str, list[dict]], watchlist: tuple[str, ...]) -> float | None:
    moves = [100.0 * (float(rows[-1]["c"]) / float(rows[0]["c"]) - 1.0) for s, rows in bars.items() if s in watchlist and len(rows) >= 2]
    return sum(moves) / len(moves) if moves else None


def report(result: Result, symbols: list[str]) -> str:
    """The plain text a person reads. It states what the run is and is not."""
    wr = "no closed trades" if result.win_rate_pct is None else f"{result.win_rate_pct:.1f}%"
    avg = "n/a" if result.avg_trade_pct is None else f"{result.avg_trade_pct:+.2f}%"
    bench = "n/a" if result.benchmark_pct is None else f"{result.benchmark_pct:+.2f}%"
    sharpe = "n/a (too few days or a flat curve)" if result.sharpe_ratio is None else f"{result.sharpe_ratio:.2f}"
    lines = [
        f"backtest of the example rule on {', '.join(symbols)}, {result.first_date} to {result.last_date}",
        f"start equity {result.start_equity:,.2f}, end equity {result.end_equity:,.2f}, return {result.return_pct:+.2f}%",
        f"max drawdown {result.max_drawdown_pct:.2f}% (closing marks), Sharpe ratio {sharpe} (daily changes, 252 days a year, risk free rate 0)",
        f"trades {len(result.trades)}, win rate {wr}, average trade {avg}, stopped out {result.stopped()}",
        f"equal weight buy and hold of the same symbols over the same days: {bench}",
    ]
    if result.refused:
        lines.append("orders the risk gateway refused: " + "; ".join(f"{n} x {why}" for why, n in sorted(result.refused.items())))
    lines.append(
        "decisions on the close, fills at the next open, stops fill at the stop or the open on a gap, "
        "no fees or slippage, one run on one stretch of history: this describes the past and promises nothing."
    )
    return "\n".join(lines)
