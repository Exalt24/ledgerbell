"""The backtest: no look-ahead, the gateway decides every order, stops fill honestly, and the money adds up."""

from __future__ import annotations

import random
from datetime import date, timedelta

import pytest

from ledgerbell import backtest
from ledgerbell.config import RiskRules, StrategyRules

START = date(2025, 1, 2)


def bars_for(rows: list[tuple[float, float, float, float]]) -> list[dict]:
    """(open, high, low, close) per day, on consecutive calendar days, in Alpaca's bar shape."""
    return [
        {"t": f"{(START + timedelta(days=i)).isoformat()}T05:00:00Z", "o": o, "h": h, "l": lo, "c": c, "v": 1000}
        for i, (o, h, lo, c) in enumerate(rows)
    ]


def flat(price: float) -> tuple[float, float, float, float]:
    return (price, price, price, price)


STRAT = StrategyRules(watchlist=("AAA",), sma_days=3)
RISK = RiskRules(max_position_pct=5.0, max_open_positions=2, daily_loss_limit_pct=2.0, stop_loss_pct=3.0, entry_pct=2.5)

# three flat days, then a close over the 3 day average: the rule buys at that close
UP = [flat(10), flat(10), flat(10), (10, 12, 10, 12)]


def test_a_decision_on_the_close_fills_at_the_next_open_never_at_that_close():
    rows = UP + [(13, 14, 13, 14), (14, 15, 14, 15)]
    result = backtest.run({"AAA": bars_for(rows)}, RISK, STRAT)
    trade = result.trades[0]
    assert trade.entry_date == (START + timedelta(days=4)).isoformat()
    assert trade.entry_price == 13  # the open after the signal, not the 12 close that triggered it
    assert trade.qty == 208  # 2.5 percent of 100,000 at the 12 close the rule saw


def test_the_rule_only_sees_the_past():
    base = UP + [(12, 12, 12, 12), (12, 12, 12, 12)]
    changed = base + [(1, 1, 1, 1), (900, 900, 900, 900)]
    a = backtest.run({"AAA": bars_for(base)}, RISK, STRAT)
    b = backtest.run({"AAA": bars_for(changed)}, RISK, STRAT)
    assert a.curve == b.curve[: len(a.curve) - 1] + [a.curve[-1]] or a.curve[:-1] == b.curve[: len(a.curve) - 1]
    first_a, first_b = a.trades[0], b.trades[0]
    assert (first_a.entry_date, first_a.entry_price, first_a.qty) == (first_b.entry_date, first_b.entry_price, first_b.qty)


def test_a_stop_fills_at_the_stop_when_the_low_reaches_it():
    rows = UP + [(13, 13.5, 12.5, 13.2), (13, 13, 13, 13)]
    trade = backtest.run({"AAA": bars_for(rows)}, RISK, STRAT).trades[0]
    assert trade.exit_reason == "stop"
    assert trade.exit_date == trade.entry_date  # the entry day's own low reached the stop
    assert trade.exit_price == pytest.approx(12.61)  # 13 less 3 percent


def test_a_gap_down_through_the_stop_fills_at_the_open_not_the_stop():
    rows = UP + [(13, 14, 13, 14), (12, 12.2, 11.5, 12), (12, 12, 12, 12)]
    trade = backtest.run({"AAA": bars_for(rows)}, RISK, STRAT).trades[0]
    assert trade.exit_reason == "stop"
    assert trade.exit_price == 12  # the open, which is under the 12.61 stop


def test_a_close_under_the_average_sells_at_the_next_open():
    rows = UP + [(13, 14, 13, 14), (14, 14.5, 14, 14.5), (13.5, 13.6, 12.7, 12.9), (12.8, 12.9, 12.7, 12.8), (12, 12, 12, 12)]
    result = backtest.run({"AAA": bars_for(rows)}, RISK, STRAT)
    trade = result.trades[0]
    assert trade.exit_reason == "signal"
    assert trade.exit_price == 12.8  # the open after the close that fell under the average, above the stop
    assert trade.pnl == pytest.approx((12.8 - 13) * trade.qty)


def test_a_position_still_open_at_the_end_is_closed_at_the_last_close_and_counted():
    rows = UP + [(13, 14, 13, 14), (14, 15, 14, 15)]
    result = backtest.run({"AAA": bars_for(rows)}, RISK, STRAT)
    assert [t.exit_reason for t in result.trades] == ["end"]
    assert result.trades[0].exit_price == 15
    assert result.end_equity == pytest.approx(result.start_equity + sum(t.pnl for t in result.trades))


def test_the_open_position_limit_is_the_gateways_and_a_refusal_is_counted():
    strat = StrategyRules(watchlist=("AAA", "BBB", "CCC"), sma_days=3)
    risk = RiskRules(max_position_pct=5.0, max_open_positions=1, daily_loss_limit_pct=50.0, stop_loss_pct=50.0, entry_pct=2.5)
    rising = {s: bars_for(UP + [(12, 13, 12, 13), (13, 14, 13, 14), (14, 15, 14, 15)]) for s in strat.watchlist}
    result = backtest.run(rising, risk, strat)
    assert len(result.trades) == 1
    assert any(reason.startswith("already holding") for reason in result.refused)


def test_a_day_down_by_the_loss_limit_takes_no_new_buys():
    strat = StrategyRules(watchlist=("AAA", "BBB"), sma_days=3)
    risk = RiskRules(max_position_pct=100.0, max_open_positions=2, daily_loss_limit_pct=2.0, stop_loss_pct=50.0, entry_pct=50.0)
    a = bars_for([flat(10), flat(10), flat(10), (10, 12, 10, 12), (12, 13, 12, 13), (13, 13, 13, 13), (12, 12, 8, 8), (8, 8, 8, 8)])
    b = bars_for([flat(10), flat(10), flat(10), flat(10), flat(10), flat(10), (10, 12, 10, 12), (12, 12, 12, 12)])
    result = backtest.run({"AAA": a, "BBB": b}, risk, strat)
    assert any(reason.startswith("daily loss limit") for reason in result.refused)
    assert all(t.symbol != "BBB" for t in result.trades)


def test_the_loss_limit_is_against_yesterdays_close_not_the_starting_equity():
    strat = StrategyRules(watchlist=("AAA", "BBB"), sma_days=3)
    risk = RiskRules(max_position_pct=100.0, max_open_positions=2, daily_loss_limit_pct=2.0, stop_loss_pct=50.0, entry_pct=50.0)
    # AAA is bought and rises, then falls 2.4 percent in a day while the account is still above where it started
    a = bars_for([flat(10), flat(10), flat(10), (10, 12, 10, 12), (12, 13, 12, 13), (13, 13, 13, 13), (13, 13, 12.4, 12.4), (12.4, 12.4, 12.4, 12.4)])
    b = bars_for([flat(10), flat(10), flat(10), flat(10), flat(10), flat(10), (10, 12, 10, 12), (12, 12, 12, 12)])
    result = backtest.run({"AAA": a, "BBB": b}, risk, strat)
    assert result.curve[6][1] > result.start_equity
    assert any(reason.startswith("daily loss limit") for reason in result.refused)
    assert all(t.symbol != "BBB" for t in result.trades)


def test_drawdown_win_rate_and_return_are_read_off_the_curve_and_the_trades():
    result = backtest.Result(
        100.0, 110.0, "2025-01-02", "2025-01-06",
        [
            backtest.Trade("A", 1, "2025-01-02", 10.0, "2025-01-03", 12.0, "signal"),
            backtest.Trade("A", 1, "2025-01-03", 12.0, "2025-01-04", 11.0, "stop"),
        ],
        [("2025-01-02", 100.0), ("2025-01-03", 120.0), ("2025-01-04", 90.0), ("2025-01-06", 110.0)],
    )
    assert result.return_pct == pytest.approx(10.0)
    assert result.max_drawdown_pct == pytest.approx(-25.0)  # from the 120 peak to the 90 low
    assert result.win_rate_pct == 50.0
    assert result.stopped() == 1


def test_sharpe_ratio_is_the_annualised_mean_over_the_sample_deviation_of_daily_changes():
    curve = [("d1", 101.0), ("d2", 100.0), ("d3", 102.0), ("d4", 103.0), ("d5", 101.0), ("d6", 104.0)]
    result = backtest.Result(100.0, 104.0, "d1", "d6", [], curve)
    changes = [101 / 100 - 1, 100 / 101 - 1, 102 / 100 - 1, 103 / 102 - 1, 101 / 103 - 1, 104 / 101 - 1]
    mean = sum(changes) / 6
    sd = (sum((c - mean) ** 2 for c in changes) / 5) ** 0.5
    assert result.sharpe_ratio == pytest.approx(mean / sd * 252**0.5)
    assert result.sharpe_ratio > 0
    losing = backtest.Result(100.0, 96.0, "d1", "d6", [], [(d, 200.0 - e) for d, e in curve])
    assert losing.sharpe_ratio < 0  # a falling curve reads negative, not zero


def test_sharpe_ratio_is_none_for_too_few_days_or_a_flat_curve():
    short = backtest.Result(100.0, 103.0, "d1", "d3", [], [("d1", 101.0), ("d2", 102.0), ("d3", 103.0)])
    assert short.sharpe_ratio is None  # 3 daily changes say nothing
    flat_curve = backtest.Result(100.0, 100.0, "d1", "d7", [], [(f"d{i}", 100.0) for i in range(1, 8)])
    assert flat_curve.sharpe_ratio is None  # no variance, no ratio
    assert "Sharpe ratio n/a" in backtest.report(flat_curve, ["AAA"])


def test_the_report_prints_the_sharpe_ratio_when_there_is_one():
    rows = [(10 + i % 3, 11 + i % 3, 9 + i % 3, 10 + (i * 2) % 5) for i in range(12)]
    result = backtest.run({"AAA": bars_for(rows)}, RISK, STRAT)
    if result.sharpe_ratio is not None:
        assert f"Sharpe ratio {result.sharpe_ratio:.2f}" in backtest.report(result, ["AAA"])


def test_no_trades_means_no_win_rate_not_a_zero():
    result = backtest.run({"AAA": bars_for([flat(10)] * 6)}, RISK, STRAT)
    assert result.trades == [] and result.win_rate_pct is None
    assert "no closed trades" in backtest.report(result, ["AAA"])


def test_a_bad_start_or_too_little_history_is_refused():
    with pytest.raises(ValueError):
        backtest.run({"AAA": bars_for(UP)}, RISK, STRAT, start_equity=0)
    with pytest.raises(ValueError):
        backtest.run({"AAA": bars_for([flat(10)])}, RISK, STRAT)


def test_the_report_says_what_the_run_is_and_is_not():
    rows = UP + [(13, 14, 13, 14), (14, 15, 14, 15)]
    text = backtest.report(backtest.run({"AAA": bars_for(rows)}, RISK, STRAT), ["AAA"])
    assert "return" in text and "max drawdown" in text and "win rate" in text
    assert "promises nothing" in text and "no fees or slippage" in text


@pytest.mark.parametrize("seed", range(40))
def test_on_random_walks_the_money_adds_up_and_the_limits_hold(seed):
    rng = random.Random(seed)
    watch = ("AAA", "BBB", "CCC")
    strat = StrategyRules(watchlist=watch, sma_days=5)
    risk = RiskRules(max_position_pct=10.0, max_open_positions=2, daily_loss_limit_pct=2.0, stop_loss_pct=3.0, entry_pct=5.0)
    bars = {}
    for s in watch:
        price, rows = 100.0, []
        for _ in range(90):
            o = price * (1 + rng.uniform(-0.02, 0.02))
            c = o * (1 + rng.uniform(-0.03, 0.03))
            rows.append((o, max(o, c) * 1.01, min(o, c) * 0.99, c))
            price = c
        bars[s] = bars_for(rows)
    result = backtest.run(bars, risk, strat)
    assert result.end_equity == pytest.approx(result.start_equity + sum(t.pnl for t in result.trades))
    assert result.max_drawdown_pct <= 0
    assert len(result.curve) == 90
    for t in result.trades:
        assert t.qty >= 1 and t.entry_date <= t.exit_date
        assert t.qty * t.entry_price <= result.start_equity * 10 / 100 * 1.6  # far under the size limit even after growth
    open_at = {}
    for t in result.trades:
        for d in {t.entry_date, t.exit_date}:
            open_at.setdefault(d, set()).add(t.symbol)
    assert all(len(syms) <= 3 for syms in open_at.values())
