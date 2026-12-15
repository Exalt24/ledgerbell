"""Several accounts under one install: isolation first, then the combined view.

Every test runs against the local stand-in server serving three separate accounts (one book per key id). No network.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from types import SimpleNamespace

import pytest
import requests

from ledgerbell import cli, config, dashboard, fleet, heartbeat, risk, routines, standin
from ledgerbell.alerts import Notifier
from ledgerbell.alpaca import Account, AlpacaError
from ledgerbell.config import AccountSpec, AlertSettings, Config, ConfigError
from ledgerbell.desk import clear_global_kill, kill_all
from ledgerbell.risk import Proposal
from ledgerbell.runlog import RunLog

from .conftest import NOW, Capture
from .fakes import AIRTABLE_TOKEN, BASE_ID, TABLE_NAME

TODAY = date(2026, 11, 9)
STAND_IN = {
    "key-alpha": {"secret": "secret-alpha", "cash": 100_000.0},
    "key-beta": {"secret": "secret-beta", "cash": 100_000.0},
    "key-gamma": {"secret": "secret-gamma", "cash": 100_000.0},
}
ENV = {"ALPHA_KEY": "key-alpha", "ALPHA_SECRET": "secret-alpha", "BETA_KEY": "key-beta", "BETA_SECRET": "secret-beta",
       "GAMMA_KEY": "key-gamma", "GAMMA_SECRET": "secret-gamma"}


def specs(**limits):
    return (
        AccountSpec("alpha", "ALPHA_KEY", "ALPHA_SECRET", **limits),
        AccountSpec("beta", "BETA_KEY", "BETA_SECRET", max_position_pct=2.0, **limits),
        AccountSpec("gamma", "GAMMA_KEY", "GAMMA_SECRET", watchlist=("SPY", "QQQ"), **limits),
    )


def prop(sym="AAPL", side="buy", qty=1000, price=190.0):
    return Proposal(sym, side, qty, price, "test", "strategy")


@pytest.fixture()
def three(tmp_path):
    srv, _ = standin.start(accounts=STAND_IN)
    url = f"http://127.0.0.1:{srv.server_port}"
    cfg = Config(mode="standin", base_url=url, data_url=url, state_dir=tmp_path / "state", accounts=specs(),
                 alerts=AlertSettings(webhook_url="http://hook.invalid/x"))
    members = fleet.build_fleet(cfg, ENV)
    cap = Capture()
    for m in members:
        m.desk.notifier._post = cap.post
    yield SimpleNamespace(
        cfg=cfg, members=members, desks=fleet.desks_of(members), by={m.name: m.desk for m in members}, url=url, tmp=tmp_path,
        books={"alpha": srv.books["key-alpha"], "beta": srv.books["key-beta"], "gamma": srv.books["key-gamma"]}, cap=cap, srv=srv,
    )
    srv.shutdown()


def toml_for(three, extra: str = "") -> str:
    text = (
        f'[alpaca]\nmode = "standin"\nbase_url = "{three.url}"\ndata_url = "{three.url}"\n'
        f'[paths]\nstate_dir = "{(three.tmp / "state").as_posix()}"\n{extra}'
    )
    for name, extra_keys in (("alpha", ""), ("beta", "max_position_pct = 2.0\n"), ("gamma", 'watchlist = ["SPY", "QQQ"]\n')):
        text += f'[[accounts]]\nname = "{name}"\nkey_env = "{name.upper()}_KEY"\nsecret_env = "{name.upper()}_SECRET"\n{extra_keys}'
    return text


@pytest.fixture()
def conf(three, monkeypatch):
    path = three.tmp / "config.toml"
    path.write_text(toml_for(three), encoding="utf-8")
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    return ["--config", str(path)]


# -- the config ----------------------------------------------------------------------------------------------------------


def test_no_accounts_table_means_one_default_account_on_todays_files(tmp_path):
    cfg = Config(state_dir=tmp_path / "state")
    assert cfg.accounts == () and cfg.per_account() == [cfg] and cfg.account_name == "default"
    assert cfg.kill_file == cfg.global_kill_file == tmp_path / "state" / "KILL"
    assert cfg.ledger_file == tmp_path / "state" / "ledger.jsonl" and not cfg.labelled
    assert cfg.order_prefix == "lb"


def test_the_example_config_has_no_accounts_and_loads_as_before():
    from pathlib import Path

    cfg = config.load(Path(__file__).resolve().parents[1] / "config.example.toml")
    assert cfg.accounts == () and cfg.portfolio_loss_limit_pct is None


def test_accounts_load_with_their_overrides_and_env_names(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(
        '[risk]\nmax_open_positions = 4\n[portfolio]\ndaily_loss_limit_pct = 3.5\n'
        '[[accounts]]\nname = "swing-1"\nkey_env = "ALPACA_SWING_KEY"\nsecret_env = "ALPACA_SWING_SECRET"\n'
        'max_position_pct = 3\nmax_open_positions = 2\ndaily_loss_limit_pct = 1.5\nwatchlist = ["spy"]\n'
        '[[accounts]]\nname = "plain"\nkey_env = "ALPACA_PLAIN_KEY"\nsecret_env = "ALPACA_PLAIN_SECRET"\n',
        encoding="utf-8",
    )
    cfg = config.load(p)
    swing, plain = cfg.per_account()
    assert (swing.risk.max_position_pct, swing.risk.max_open_positions, swing.risk.daily_loss_limit_pct) == (3.0, 2, 1.5)
    assert swing.strategy.watchlist == ("SPY",) and swing.risk.entry_pct == 2.5
    assert plain.risk == cfg.risk and plain.risk.max_open_positions == 4 and plain.strategy == cfg.strategy
    assert cfg.portfolio_loss_limit_pct == 3.5


@pytest.mark.parametrize("body, message", [
    ('name = "a b"\nkey_env = "A_KEY"\nsecret_env = "A_SEC"\n', "name must be"),
    ('name = "a"\nkey_env = "PKABCDEF123456789"\nsecret_env = "A_SEC"\n', "NAME of an environment variable"),
    ('name = "a"\nkey_env = "a_key"\nsecret_env = "A_SEC"\n', "NAME of an environment variable"),
    ('name = "a"\nkey_env = "A_KEY"\n', "secret_env must be"),
    ('name = "a"\nkey_env = "A_KEY"\nsecret_env = "A_SEC"\nmax_postion_pct = 3\n', "unknown setting"),
    ('name = "a"\nkey_env = "A_KEY"\nsecret_env = "A_SEC"\nmax_position_pct = 90\n', "accounts 'a'"),
    ('name = "a"\nkey_env = "A_KEY"\nsecret_env = "A_SEC"\nwatchlist = []\n', "watchlist"),
])
def test_a_bad_account_table_is_refused_at_load(tmp_path, body, message):
    p = tmp_path / "c.toml"
    p.write_text("[[accounts]]\n" + body, encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        config.load(p)


def test_two_accounts_cannot_share_a_name_or_a_key(tmp_path):
    one = '[[accounts]]\nname = "A"\nkey_env = "A_KEY"\nsecret_env = "A_SEC"\n'
    p = tmp_path / "c.toml"
    p.write_text(one + one.replace("A_KEY", "B_KEY").replace("A_SEC", "B_SEC").replace('"A"', '"a"'), encoding="utf-8")
    with pytest.raises(ConfigError, match="share a name"):
        config.load(p)
    p.write_text(one + one.replace('"A"', '"B"'), encoding="utf-8")
    with pytest.raises(ConfigError, match="same environment variable"):
        config.load(p)


def test_a_key_is_read_from_the_named_variables_and_a_missing_one_is_named():
    spec = AccountSpec("alpha", "ALPHA_KEY", "ALPHA_SECRET")
    assert config.credentials_for(spec, ENV) == ("key-alpha", "secret-alpha")
    with pytest.raises(ConfigError, match="ALPHA_SECRET"):
        config.credentials_for(spec, {"ALPHA_KEY": "x"})


# -- isolation: each account has its own gateway, files and limits -------------------------------------------------------


def test_every_account_has_its_own_ledger_kill_and_plan_files(three):
    files = [(d.cfg.ledger_file, d.cfg.kill_file, d.cfg.plan_file) for d in three.desks]
    assert len({f for triple in files for f in triple}) == 9
    assert three.by["alpha"].cfg.kill_file == three.tmp / "state" / "accounts" / "alpha" / "KILL"
    assert three.by["alpha"].cfg.global_kill_file == three.tmp / "state" / "KILL"


def test_a_kill_on_one_account_leaves_the_others_trading(three):
    three.by["alpha"].execute(prop(qty=5), "open", TODAY)
    three.by["beta"].execute(prop(qty=5), "open", TODAY)
    three.by["alpha"].engage_kill("alpha only")
    assert three.by["alpha"].kill_engaged() and not three.by["beta"].kill_engaged() and not three.by["gamma"].kill_engaged()
    assert three.books["alpha"].positions == {} and three.books["beta"].positions["AAPL"]["qty"] == 5
    assert not three.by["alpha"].execute(prop(qty=5), "midday", TODAY).submitted
    assert three.by["beta"].execute(prop(qty=5), "midday", TODAY).submitted
    assert not three.by["beta"].cfg.kill_file.exists() and not three.cfg.global_kill_file.exists()


def test_a_global_kill_stops_every_account_and_flattens_them(three):
    for name in ("alpha", "beta"):
        three.by[name].execute(prop(qty=5), "open", TODAY)
    results = kill_all(three.desks, "stop everything")
    assert [r["account"] for r in results] == ["alpha", "beta", "gamma"] and all(r["problems"] == [] for r in results)
    assert three.cfg.global_kill_file.exists() and not any(d.cfg.kill_file.exists() for d in three.desks)
    assert all(d.kill_engaged() and d.kill_info()["reason"] == "stop everything" for d in three.desks)
    assert all(not b.positions for b in three.books.values())
    assert not any(d.execute(prop(qty=5), "open", TODAY).submitted for d in three.desks)
    assert clear_global_kill(three.desks) is True and not any(d.kill_engaged() for d in three.desks)
    assert three.by["gamma"].execute(prop("SPY", qty=1, price=520.0), "open", TODAY).submitted


def test_the_global_kill_flag_is_written_before_any_broker_is_called(three, monkeypatch):
    """While alpha's broker is being asked to flatten, gamma (flattened last) must already be blocked from trading."""
    seen = []
    monkeypatch.setattr(three.by["alpha"].client, "cancel_all_orders", lambda: seen.append(three.by["gamma"].kill_engaged()) or [])
    kill_all(three.desks, "x")
    assert seen == [True]


def test_clearing_the_global_kill_leaves_an_account_that_was_killed_on_its_own(three):
    three.by["beta"].engage_kill("beta alone")
    kill_all(three.desks, "all")
    clear_global_kill(three.desks)
    assert three.by["beta"].kill_engaged() and not three.by["alpha"].kill_engaged()


def test_the_same_symbol_and_side_on_two_accounts_gets_two_distinct_order_ids(three):
    for name in ("alpha", "beta"):
        assert three.by[name].execute(prop(qty=5), "open", TODAY).submitted
    assert three.books["alpha"].client_ids == {"lb-alpha-open-2026-11-09-AAPL-buy"}
    assert three.books["beta"].client_ids == {"lb-beta-open-2026-11-09-AAPL-buy"}


def test_two_accounts_on_one_broker_book_never_collide_on_an_order_id(tmp_path):
    srv, _ = standin.start(accounts={"key-one": {"secret": "s", "cash": 100_000.0}})
    try:
        url = f"http://127.0.0.1:{srv.server_port}"
        cfg = Config(mode="standin", base_url=url, data_url=url, state_dir=tmp_path / "state", accounts=specs()[:2])
        env = {"ALPHA_KEY": "key-one", "ALPHA_SECRET": "s", "BETA_KEY": "key-one", "BETA_SECRET": "s"}
        a, b = fleet.desks_of(fleet.build_fleet(cfg, env))
        assert a.execute(prop(qty=5), "open", TODAY).submitted and b.execute(prop(qty=5), "open", TODAY).submitted
        assert srv.books["key-one"].client_ids == {"lb-alpha-open-2026-11-09-AAPL-buy", "lb-beta-open-2026-11-09-AAPL-buy"}
    finally:
        srv.shutdown()


def test_a_single_account_keeps_todays_order_id_and_files(desk, server, cfg):
    assert desk._cid("open", TODAY, "AAPL", "buy") == "lb-open-2026-11-09-AAPL-buy" and desk.label == ""
    assert desk.execute(prop(qty=5), "open", TODAY).submitted
    assert server[1].client_ids == {"lb-open-2026-11-09-AAPL-buy"}
    assert desk.cfg is cfg and desk.cfg.kill_file == desk.cfg.global_kill_file


def test_a_per_account_override_applies_only_to_that_account(three):
    sizes = {n: three.by[n].execute(prop(qty=1000), "open", TODAY) for n in ("alpha", "beta")}
    assert sizes["alpha"].verdict.qty == 26 and sizes["beta"].verdict.qty == 10  # 5 percent and 2 percent of 100,000 at 190
    gamma = three.by["gamma"].execute(prop("AAPL", qty=5), "open", TODAY)
    assert not gamma.submitted and "watchlist" in gamma.verdict.reasons[0]
    assert three.by["alpha"].execute(prop("MSFT", qty=1, price=410.0), "open", TODAY).submitted  # the same symbol alpha may trade
    assert three.by["alpha"].cfg.risk.max_position_pct == 5.0 and three.by["gamma"].cfg.risk.max_position_pct == 5.0


# -- the routines loop over the accounts ---------------------------------------------------------------------------------


@pytest.mark.parametrize("failure", [RuntimeError("tape unreachable"), AlpacaError(503, "broker down")])
def test_a_crash_or_a_broker_error_in_one_account_does_not_stop_the_others(three, monkeypatch, failure):
    def boom(*a, **k):
        raise failure

    monkeypatch.setattr(three.by["alpha"].client, "daily_bars", boom)
    monkeypatch.setattr(three.by["alpha"].client, "account", boom)
    runs = routines.run_all("open", three.desks, NOW, None)
    by = {r.account: r for r in runs}
    assert by["alpha"].result is None and type(failure).__name__ in by["alpha"].error
    assert by["beta"].result.status == "done" and by["gamma"].result.status == "done"
    assert three.books["beta"].positions and three.books["gamma"].positions and not three.books["alpha"].positions
    assert "routine_crashed" in [e["event"] for e in three.by["alpha"].ledger.read()]
    assert "routine_crashed" not in [e["event"] for e in three.by["beta"].ledger.read()]
    assert any("crashed" in text["text"] and text["text"].startswith("[alpha]") for _, text in three.cap.posts)


def test_a_skip_in_one_account_does_not_stop_the_others(three):
    three.by["alpha"].engage_kill("alpha only")
    runs = {r.account: r.result.status for r in routines.run_all("open", three.desks, NOW, None)}
    assert runs == {"alpha": "skipped", "beta": "done", "gamma": "done"}


def test_an_unknown_routine_is_refused_before_any_account_runs(three):
    with pytest.raises(ValueError):
        routines.run_all("lunch", three.desks, NOW, None)
    assert all(not d.ledger.read() for d in three.desks)


def test_alerts_name_the_account_only_when_there_are_several(three, desk, capture):
    routines.run_all("eod", three.desks, NOW, None)
    subjects = [t["text"].splitlines()[0] for _, t in three.cap.posts]
    assert sorted(subjects) == ["[alpha] End of day recap", "[beta] End of day recap", "[gamma] End of day recap"]
    routines.run("eod", desk, NOW, None)
    assert capture.posts[0][1]["text"].startswith("End of day recap")


def test_a_notifier_prefixes_the_account_in_every_subject():
    cap = Capture()
    Notifier(AlertSettings(webhook_url="http://x.invalid/"), http_post=cap.post, account="alpha").send("Hello", "body")
    Notifier(AlertSettings(webhook_url="http://x.invalid/"), http_post=cap.post).send("Hello", "body")
    assert [t["text"] for _, t in cap.posts] == ["[alpha] Hello\nbody", "Hello\nbody"]


def test_the_run_log_gets_an_account_column_only_with_several_accounts(three, airtable, desk):
    airtable.tables.add(TABLE_NAME)
    for d in three.desks:
        d.runlog = RunLog(BASE_ID, TABLE_NAME, AIRTABLE_TOKEN, airtable.url, sleep=lambda s: None)
    routines.run_all("eod", three.desks, NOW, None)
    assert sorted(r["fields"]["Account"] for r in airtable.records.values()) == ["alpha", "beta", "gamma"]
    airtable.records.clear()
    desk.runlog = RunLog(BASE_ID, TABLE_NAME, AIRTABLE_TOKEN, airtable.url, sleep=lambda s: None)
    routines.run("eod", desk, NOW, None)
    assert "Account" not in next(iter(airtable.records.values()))["fields"]


def test_the_weekly_run_writes_one_report_that_shows_every_account(three):
    routines.run_all("open", three.desks, NOW, None)
    routines.run_all("weekly", three.desks, NOW, None)
    report = (three.tmp / "state" / "weekly-2026-11-09.txt").read_text(encoding="utf-8")
    assert all(f"== {n} ==" in report for n in ("alpha", "beta", "gamma")) and "across 3 accounts" in report
    assert (three.tmp / "state" / "accounts" / "beta" / "weekly-2026-11-09.txt").exists()


def test_the_eod_run_writes_one_dashboard_that_shows_every_account(three):
    routines.run_all("eod", three.desks, NOW, None)
    page = (three.tmp / "state" / "dashboard.html").read_text(encoding="utf-8")
    assert "3 accounts" in page and all(f"<h2>{n}</h2>" in page for n in ("alpha", "beta", "gamma"))


# -- the portfolio wide guard --------------------------------------------------------------------------------------------


def acct(equity, last):
    return Account(equity, last, 0.0, 0.0, False)


def test_the_portfolio_loss_limit_is_a_pure_function_with_a_hard_edge():
    two = [acct(98.0, 100.0), acct(100.0, 100.0)]  # together down exactly 1 percent
    assert risk.portfolio_loss_breached(two, 1.0) is True  # at the limit counts, like the per account rule
    assert risk.portfolio_loss_breached(two, 1.01) is False
    assert risk.portfolio_loss_breached(two, None) is False
    assert risk.portfolio_loss_breached([], 1.0) is False and risk.portfolio_loss_breached([acct(5.0, 0.0)], 1.0) is False
    assert risk.portfolio_loss_breached([acct(50.0, 100.0), acct(150.0, 100.0)], 1.0) is False  # one account's loss is another's gain


def hold_and_drop(three):
    """Each account holds about its own size limit in one name, then that name halves: about 2 percent down together."""
    for d in three.desks:
        d.execute(prop("SPY", qty=1000, price=520.0) if d.cfg.account_name == "gamma" else prop("AAPL", qty=1000), "open", TODAY)
    for b in three.books.values():
        b.set_prices({"AAPL": 95.0, "SPY": 260.0})


def test_a_combined_loss_past_the_limit_engages_the_global_kill_even_when_no_account_hit_its_own(three, tmp_path):
    cfg = replace(three.cfg, accounts=specs(daily_loss_limit_pct=9.0), portfolio_loss_limit_pct=1.0)
    desks = fleet.desks_of(fleet.build_fleet(cfg, ENV))
    hold_and_drop(three)
    assert all(not risk.daily_loss_breached(d.client.account(), d.cfg.risk) for d in desks)
    runs = routines.run_all("midday", desks, NOW, None)
    assert cfg.global_kill_file.exists() and all(d.kill_engaged() for d in desks)
    assert not any(d.cfg.kill_file.exists() for d in desks) and "combined daily loss limit" in desks[0].kill_info()["reason"]
    assert [r.result.status for r in runs] == ["skipped"] * 3


def test_a_combined_loss_inside_the_limit_leaves_every_account_trading(three):
    cfg = replace(three.cfg, accounts=specs(daily_loss_limit_pct=9.0), portfolio_loss_limit_pct=50.0)
    desks = fleet.desks_of(fleet.build_fleet(cfg, ENV))
    hold_and_drop(three)
    runs = routines.run_all("midday", desks, NOW, None)
    assert not cfg.global_kill_file.exists() and [r.result.status for r in runs] == ["done"] * 3


def test_the_combined_guard_waits_for_the_market_to_open(three):
    cfg = replace(three.cfg, accounts=specs(daily_loss_limit_pct=9.0), portfolio_loss_limit_pct=1.0)
    desks = fleet.desks_of(fleet.build_fleet(cfg, ENV))
    hold_and_drop(three)
    for b in three.books.values():
        b.is_open = False
    assert routines.guard_portfolio("midday", desks) is None and not cfg.global_kill_file.exists()


# -- the combined view ---------------------------------------------------------------------------------------------------


def test_the_snapshot_lists_every_account_with_its_figures_and_its_last_routine(three):
    routines.run_all("open", three.desks, NOW, None)
    views = {v.name: v for v in (fleet.snapshot(m) for m in three.members)}
    assert sorted(views) == ["alpha", "beta", "gamma"] and all(v.mode == "stand-in" and v.account for v in views.values())
    assert views["alpha"].last[:2] == ("open", "done") and len(views["alpha"].positions) == len(three.books["alpha"].positions)


def test_last_run_reads_done_skipped_crashed_and_interrupted_from_the_ledger():
    start = {"routine": "open", "event": "routine_start", "ts": "t1"}
    assert fleet.last_run([]) is None
    assert fleet.last_run([start]) == ("open", "started", "t1")
    assert fleet.last_run([start, {"routine": "open", "event": "routine_done", "ts": "t2"}])[1] == "done"
    assert fleet.last_run([start, {"routine": "open", "event": "skipped", "ts": "t2"}])[1] == "skipped"
    assert fleet.last_run([start, {"routine": "open", "event": "routine_crashed", "ts": "t2"}])[1] == "crashed"


def test_the_accounts_command_prints_one_row_per_account_and_a_total(three, conf, capsys):
    routines.run_all("open", three.desks, NOW, None)
    three.by["gamma"].engage_kill("by hand")
    capsys.readouterr()
    assert cli.main([*conf, "accounts"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split()[:2] == ["account", "mode"] and [ln.split()[0] for ln in lines[1:]] == ["alpha", "beta", "gamma", "total"]
    alpha, gamma = lines[1], lines[3]
    assert "stand-in" in alpha and "open done" in alpha and "off" in alpha and "ENGAGED" in gamma
    assert f"{three.books['alpha'].equity():,.2f}" in alpha


def test_the_accounts_command_shows_an_unreachable_account_and_still_lists_the_rest(three, conf, capsys, monkeypatch):
    monkeypatch.delenv("BETA_SECRET")
    assert cli.main([*conf, "accounts"]) == 1
    out = capsys.readouterr().out
    assert "unreachable" in out and "BETA_SECRET" in out and "alpha" in out and "gamma" in out


def test_the_accounts_command_on_a_single_account_config_prints_one_default_row(cfg, tmp_path, monkeypatch, capsys):
    toml = tmp_path / "c.toml"
    toml.write_text(f'[alpaca]\nmode = "standin"\nbase_url = "{cfg.base_url}"\ndata_url = "{cfg.data_url}"\n'
                    f'[paths]\nstate_dir = "{(tmp_path / "st").as_posix()}"\n', encoding="utf-8")
    monkeypatch.setenv("APCA_API_KEY_ID", standin.KEY)
    monkeypatch.setenv("APCA_API_SECRET_KEY", standin.SECRET)
    assert cli.main(["--config", str(toml), "accounts"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2 and lines[1].split()[0] == "default" and "none yet" in lines[1]


def test_the_account_flag_needs_an_accounts_config(cfg, tmp_path, monkeypatch, capsys):
    toml = tmp_path / "c.toml"
    toml.write_text(f'[alpaca]\nmode = "standin"\nbase_url = "{cfg.base_url}"\ndata_url = "{cfg.data_url}"\n', encoding="utf-8")
    monkeypatch.setenv("APCA_API_KEY_ID", standin.KEY)
    monkeypatch.setenv("APCA_API_SECRET_KEY", standin.SECRET)
    assert cli.main(["--config", str(toml), "run", "open", "--account", "x"]) == 2
    assert "--account needs" in capsys.readouterr().err


def test_the_command_line_runs_kills_and_unkills_accounts_end_to_end(three, conf, capsys):
    assert cli.main([*conf, "run", "open", "--no-model"]) == 0
    out = capsys.readouterr().out
    assert all(f"[{n}] open: done" in out for n in ("alpha", "beta", "gamma"))
    assert cli.main([*conf, "status", "--account", "beta"]) == 0 and "[beta]" in capsys.readouterr().out
    assert cli.main([*conf, "kill", "--account", "alpha", "--reason", "cli"]) == 0
    assert three.by["alpha"].kill_engaged() and not three.by["beta"].kill_engaged()
    assert cli.main([*conf, "run", "open", "--no-model"]) == 0  # alpha skips, the others still run: not every account skipped
    assert "[alpha] open: skipped" in capsys.readouterr().out
    assert cli.main([*conf, "kill", "--reason", "all"]) == 0 and three.cfg.global_kill_file.exists()
    assert cli.main([*conf, "run", "open", "--no-model"]) == 3  # every account skipped
    assert cli.main([*conf, "unkill"]) == 2
    assert cli.main([*conf, "unkill", "--yes"]) == 0 and "still killed on their own: alpha" in capsys.readouterr().out
    assert cli.main([*conf, "unkill", "--yes", "--account", "alpha"]) == 0 and not three.by["alpha"].kill_engaged()
    assert cli.main([*conf, "run", "open", "--no-model", "--account", "nobody"]) == 2


def test_a_crashing_account_gives_exit_code_one_and_the_others_still_run(three, conf, capsys, monkeypatch):
    monkeypatch.setattr(three.srv.books["key-alpha"], "equity", lambda: (_ for _ in ()).throw(RuntimeError("book broke")))
    assert cli.main([*conf, "run", "open", "--no-model"]) == 1
    out = capsys.readouterr().out
    assert "[alpha] open: crashed" in out and "[beta] open: done" in out and "[gamma] open: done" in out


def test_the_dashboard_command_writes_one_page_for_every_account(three, conf):
    out = three.tmp / "d.html"
    assert cli.main([*conf, "dashboard", "--out", str(out)]) == 0
    assert all(f"<td>{n}</td>" in out.read_text(encoding="utf-8") for n in ("alpha", "beta", "gamma"))


def test_the_combined_dashboard_escapes_what_it_shows_and_banners_a_kill(three):
    three.by["beta"].engage_kill("<script>alert(1)</script>")
    views = [fleet.snapshot(m) for m in three.members]
    views[0].error, views[0].account = "<b>broker said no</b>", None
    page = dashboard.render_many(views)
    assert "&lt;script&gt;" in page and "<script>alert" not in page and "<b>broker" not in page
    assert "KILL SWITCH ENGAGED (account)" in page and "ENGAGED (account)" in page


def test_the_heartbeat_lists_every_account_and_holds_no_figure(three):
    routines.run_all("open", three.desks, NOW, None)
    three.by["gamma"].engage_kill("x")
    beat = heartbeat.write(three.cfg, three.tmp / "site" / "status.json", NOW)
    assert [a["name"] for a in beat["accounts"]] == ["alpha", "beta", "gamma"]
    assert [a["kill_engaged"] for a in beat["accounts"]] == [False, False, True] and beat["kill_engaged"] is True
    text = (three.tmp / "site" / "status.json").read_text(encoding="utf-8")
    assert json.loads(text) == beat and "equity" not in text and "AAPL" not in text
    assert beat["last_event_at"] == max(a["last_event_at"] for a in beat["accounts"])


def test_the_heartbeat_reports_a_global_kill_and_a_single_account_file_is_unchanged(three, tmp_path):
    kill_all(three.desks, "all")
    assert heartbeat.write(three.cfg, tmp_path / "s.json", NOW)["kill_engaged"] is True
    plain = heartbeat.write(Config(state_dir=tmp_path / "one"), tmp_path / "p.json", NOW)
    assert set(plain) == {"generated_at", "last_event_at", "last_routine", "kill_engaged", "mode"}


# -- the stand-in serves several accounts --------------------------------------------------------------------------------


def test_the_stand_in_keeps_every_key_on_its_own_account(three):
    def get(key, secret, path):
        return requests.get(three.url + path, headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}, timeout=5)

    three.by["alpha"].execute(prop(qty=5), "open", TODAY)
    assert len(get("key-alpha", "secret-alpha", "/v2/positions").json()) == 1
    assert get("key-beta", "secret-beta", "/v2/positions").json() == []
    assert get("key-beta", "wrong", "/v2/account").status_code == 401 and get("nobody", "secret-beta", "/v2/account").status_code == 401
    assert get("key-gamma", "secret-gamma", "/v2/account").json()["cash"] == "100000.00"


def test_the_stand_in_control_endpoints_pick_an_account_by_key(three):
    requests.post(three.url + "/__standin/prices?key=key-beta", json={"AAPL": 100.0}, timeout=5)
    assert three.books["beta"].prices["AAPL"] == 100.0 and three.books["alpha"].prices["AAPL"] == 190.0
    assert requests.get(three.url + "/__standin/state?key=nobody", timeout=5).status_code == 404


def test_the_stand_in_with_no_accounts_still_serves_the_one_default_account(server):
    srv, book = server
    assert list(srv.books) == [standin.KEY] and srv.books[standin.KEY] is book


def test_a_global_kill_names_an_account_it_could_not_reach_and_still_blocks_the_rest(three, conf, capsys, monkeypatch):
    three.by["alpha"].execute(prop(qty=5), "open", TODAY)
    monkeypatch.delenv("BETA_SECRET")
    assert cli.main([*conf, "kill", "--reason", "stop"]) == 1
    assert "[beta] could not be flattened" in capsys.readouterr().err
    assert three.cfg.global_kill_file.exists() and three.by["gamma"].kill_engaged() and not three.books["alpha"].positions


def test_a_global_kill_with_no_keys_set_at_all_still_writes_the_flag_and_exits_nonzero(three, conf, capsys, monkeypatch):
    for k in ENV:
        monkeypatch.delenv(k)
    assert cli.main([*conf, "kill", "--reason", "stop"]) == 1
    assert three.cfg.global_kill_file.exists() and json.loads(three.cfg.global_kill_file.read_text(encoding="utf-8"))["reason"] == "stop"
