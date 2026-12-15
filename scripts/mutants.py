# LIFESPAN: permanent
"""Remove or flip one guard at a time in a temp copy and run the suite: it must go red every time.

    python scripts/mutants.py

A mutant that survives means a rule has no test that notices it is gone. An anchor that no longer matches
the source is reported as stale and fails the run, so the list cannot rot quietly.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

MUTANTS = [
    ("risk.py", "kill switch refuses all", "    if kill_engaged:\n        return Verdict", "    if False:\n        return Verdict"),
    ("risk.py", "watchlist check", "    if proposal.symbol not in watchlist:", "    if False:"),
    ("risk.py", "loss limit at exactly the limit", "account.day_pl_pct <= -rules.daily_loss_limit_pct", "account.day_pl_pct < -rules.daily_loss_limit_pct"),
    ("risk.py", "buys refused after the loss limit", "    if daily_loss_breached(account, rules):", "    if False:"),
    ("risk.py", "size limit counts what is held", "room = cap_value - (held.market_value if held else 0.0)", "room = cap_value"),
    ("risk.py", "max open positions", "len(positions) >= rules.max_open_positions", "len(positions) > rules.max_open_positions"),
    ("risk.py", "no short selling", "if held is None or held.qty < 1:", "if False:"),
    ("risk.py", "stop sits under the price", "price * (1 - rules.stop_loss_pct / 100)", "price * (1 + rules.stop_loss_pct / 100)"),
    ("risk.py", "buying power cap", "proposal.price)\n    qty = min(proposal.qty, max_qty, affordable)", "proposal.price)\n    qty = min(proposal.qty, max_qty)"),
    ("desk.py", "kill flag written first", "        flag.write_text(json.dumps(info), encoding=\"utf-8\")\n", "        pass\n"),
    ("desk.py", "kill cancels orders", '("cancel_orders", self.client.cancel_all_orders), ', ""),
    ("desk.py", "kill closes positions", ', ("close_positions", self.client.close_all_positions)', ""),
    ("desk.py", "loss limit engages the kill", "        if risk.daily_loss_breached(account, self.cfg.risk):\n            self.engage_kill(", "        if False:\n            self.engage_kill("),
    ("desk.py", "missing stops are fixed", "            if pos.symbol in stops:", "            if True:"),
    ("desk.py", "stop already breached means exit", "if pos.unrealized_plpc <= -limit:", "if False:"),
    ("desk.py", "idempotent client order id", 'return f"{self.cfg.order_prefix}-{routine}-{today.isoformat()}-{symbol}-{side}"', 'return f"{self.cfg.order_prefix}-{routine}-{time.time_ns()}"'),
    ("alpaca.py", "paper mode host guard", "        if trading != PAPER_HOST:", "        if False:"),
    ("alpaca.py", "live needs confirmation", "        if not cfg.live_confirmed:", "        if False:"),
    ("routines.py", "kill blocks trading routines", 'if desk.kill_engaged() and name in {"premarket", "open", "midday"}:', "if False:"),
    ("routines.py", "yesterday's plan is never replayed", 'if plan.get("date") != today:', "if False:"),
    ("routines.py", "closed market skips the open", 'if not desk.client.clock().get("is_open"):\n        return _skip(desk, "open"', 'if False:\n        return _skip(desk, "open"'),
    ("agent.py", "one re-ask with the error", "for attempt in range(2):", "for attempt in range(1):"),
    ("agent.py", "symbols must be on the watchlist", "if symbol not in watchlist:", "if False:"),
    ("dashboard.py", "html escaping", "return html.escape(str(x), quote=True)", "return str(x)"),
    ("strategy.py", "sell below the average", "if last < mean:", "if last > mean:"),
    ("cli.py", "unkill needs --yes", "        if not args.yes:", "        if False:"),
    # -- the backtest: no look-ahead, the gateway decides, stops fill honestly, the books close
    ("backtest.py", "a decision fills at the next open, not the signal close", 'fill = float(row["o"])', 'fill = float(row["c"])'),
    ("backtest.py", "a stop is hit when the low reaches it", 'if row is not None and float(row["l"]) <= held[symbol]["stop"]:', "if False:"),
    ("backtest.py", "a gap below the stop fills at the open", 'min(float(row["o"]), held[symbol]["stop"])', 'held[symbol]["stop"]'),
    ("backtest.py", "the gateway can refuse a backtest order", "            if not verdict.allowed:", "            if False:"),
    ("backtest.py", "an open position is closed at the end", 'close_out(symbol, last_day, last_close[symbol], "end")', "pass"),
    ("backtest.py", "drawdown is the worst fall from a peak", "worst = min(worst, 100.0 * (equity / peak - 1.0))", "worst = max(worst, 100.0 * (equity / peak - 1.0))"),
    ("backtest.py", "the loss limit compares with yesterday's close", "        last_equity = equity\n", "        last_equity = start_equity\n"),
    # -- the options leg: one entry per rule of the gateway, plus the exit rule, the reads and the new services
    ("risk.py", "options off in the config refuses", "    if not rules.enabled:\n        return OptionVerdict", "    if False:\n        return OptionVerdict"),
    ("risk.py", "kill switch refuses an option entry", "    if kill_engaged:  # the option leg obeys the kill switch too", "    if False:  # the option leg obeys the kill switch too"),
    ("risk.py", "single leg only", "    if proposal.legs != 1:", "    if False:"),
    ("risk.py", "no short or naked option leg", '    if proposal.side != "buy":', "    if False:"),
    ("risk.py", "buy to open only", '    if proposal.intent != "open":', "    if False:"),
    ("risk.py", "contract symbol must parse", "    if occ is None:", "    if False:"),
    ("risk.py", "option underlying on the watchlist", "    if occ.underlying not in watchlist:", "    if False:"),
    ("risk.py", "expiry minimum", "    if days < rules.min_days_to_expiry:", "    if False:"),
    ("risk.py", "expiry maximum", "    if days > rules.max_days_to_expiry:", "    if False:"),
    ("risk.py", "standard multiplier only", "    if proposal.multiplier != 100:", "    if False:"),
    ("risk.py", "loss limit blocks option entries", "    if daily_loss_breached(account, risk):", "    if False:"),
    ("risk.py", "no entry while an option has no stop", "    if unprotected:", "    if False:"),
    ("risk.py", "premium cap counts what is held", " - held_option_premium(positions)", ""),
    ("risk.py", "premium cap sized on the limit", "per_contract = limit * proposal.multiplier", "per_contract = proposal.price * proposal.multiplier"),
    ("risk.py", "option cash cap", "affordable = math.floor(account.cash / per_contract)", "affordable = max_qty"),
    ("risk.py", "stop sits under the premium", "price * (1 - rules.stop_premium_pct / 100)", "price * (1 + rules.stop_premium_pct / 100)"),
    ("risk.py", "a premium too small for a stop is refused", "    if stop < 0.01:", "    if False:"),
    ("risk.py", "entry limit sits over the ask", "limit = round(proposal.price * (1 + rules.limit_buffer_pct / 100), 2)", "limit = round(proposal.price, 2)"),
    ("desk.py", "exit stop placed after the entry fills", 'stop = self.client.submit_option_stop(contract, qty, verdict.stop_price, f"{cid}-stop")', "stop = {}"),
    ("desk.py", "unfilled entry is pending, not stopped", '        if status != "filled":', "        if False:"),
    ("desk.py", "bare option positions block entries", "bare = [p.symbol for p in positions if is_option_symbol(p.symbol) and p.symbol not in stops]", "bare = []"),
    ("desk.py", "resting option entries block entries", 'resting = [o["symbol"] for o in open_orders if is_option_symbol(o.get("symbol", "")) and o.get("side") == "buy"]', "resting = []"),
    ("desk.py", "audit knows option stops", "option = is_option_symbol(pos.symbol)", "option = False"),
    ("desk.py", "share limits ignore option positions", "positions = [p for p in self.client.positions() if not is_option_symbol(p.symbol)]", "positions = self.client.positions()"),
    ("alpaca.py", "entry is buy to open", '"position_intent": "buy_to_open",', '"position_intent": "sell_to_open",'),
    ("alpaca.py", "contracts follow the page token", 'token = page.get("next_page_token") or page.get("page_token")', "token = None"),
    ("alpaca.py", "snapshots go 100 symbols at a time", "for i in range(0, len(symbols), 100):", "for i in range(0, len(symbols), 1000):"),
    ("alpaca.py", "contracts are asked for inside the window", '"expiration_date_lte": expiry_lte.isoformat(),', '"expiration_date_lte": expiry_gte.isoformat(),'),
    ("config.py", "stop of 100 percent is not a stop", "    if opt.stop_premium_pct >= 100:", "    if False:"),
    ("config.py", "premium cap above 5 percent refused", "    if opt.max_premium_pct > 5:", "    if False:"),
    ("config.py", "unknown market data provider refused", 'if market_data.provider not in {"alpaca", "finnhub", "polygon"}:', "if False:"),
    ("config.py", "airtable log needs a base id", "if airtable.enabled and not airtable.base_id:", "if False:"),
    ("marketdata.py", "finnhub key goes in its documented header", '{"X-Finnhub-Token": key}', '{"X-Wrong-Token": key}'),
    ("marketdata.py", "finnhub zero quote is an error", 'if not q.get("c"):', "if False:"),
    ("marketdata.py", "finnhub 429 is retried", "if resp.status_code in {429, 500, 502, 503, 504} and attempt < self._retries:\n                wait", "if False:\n                wait"),
    ("routines.py", "no candles falls back to alpaca bars", "    except ProviderError as exc:\n        desk.ledger.append(\"data\", \"provider_fallback\"", "    except KeyError as exc:\n        desk.ledger.append(\"data\", \"provider_fallback\""),
    ("routines.py", "provider quotes price the orders", "prices.update(_live_prices(desk, watch))", "pass"),
    ("routines.py", "option legs only when options are on", "    if not desk.cfg.options.enabled:\n        return []", "    if False:\n        return []"),
    ("routines.py", "a dead run log never stops a routine", "except Exception as exc:  # noqa: BLE001 - the log is a convenience, the trading day is not", "except KeyboardInterrupt as exc:  # noqa: BLE001 - the log is a convenience, the trading day is not"),
    ("runlog.py", "airtable 429 waits and retries", "if resp.status_code == 429 and attempt == 0:", "if False:"),
    ("runlog.py", "table name is url encoded", "quote(self.table, safe='')", "self.table"),
    ("cli.py", "provider errors are an exit code", "except (AlpacaError, ProviderError) as exc:", "except KeyError as exc:"),
    ("routines.py", "midday scan uses the option stop share", "return desk.cfg.options.stop_premium_pct if is_option_symbol(symbol) else desk.cfg.risk.stop_loss_pct", "return desk.cfg.risk.stop_loss_pct"),
    # -- Polygon market data and the Twilio text alert (both tested against local stand-ins written from the vendors' documentation)
    ("marketdata.py", "polygon key goes in the bearer header", 'self._http.headers.update({"Authorization": f"Bearer {key}"})', 'self._http.headers.update({"Authorization": f"Token {key}"})'),
    ("marketdata.py", "polygon key never goes in the url", 'self._http.headers.update({"Authorization": f"Bearer {key}"})', 'self._http.params = {"apiKey": key}'),
    ("marketdata.py", "polygon key comes from the environment", 'secret_from_env("POLYGON_API_KEY", env)', '"demo"'),
    ("marketdata.py", "polygon 429 is retried", "{429, 500, 502, 503, 504} and attempt < self._retries:\n                fallback", "{429, 500, 502, 503, 504} and False:\n                fallback"),
    ("marketdata.py", "polygon 429 waits out the free plan's minute", "(12.0 if resp.status_code == 429 else 1.0)", "(1.0 if resp.status_code == 429 else 1.0)"),
    ("marketdata.py", "polygon retry honours retry-after", 'float(resp.headers.get("Retry-After") or fallback)', "fallback"),
    ("marketdata.py", "polygon unknown ticker is an error", 'if not bar or not bar[0].get("c"):', "if False:"),
    ("marketdata.py", "polygon bars ask for a date range", "start = today - timedelta(days=int(limit * 1.6 + 10))", "start = today"),
    ("marketdata.py", "polygon bars are cut to the limit asked", "            ][-limit:]", "            ]"),
    ("alerts.py", "sms is sent with basic auth", "data=form, auth=(sid, token), timeout=10", "data=form, timeout=10"),
    ("alerts.py", "sms is a form body", "data=form, auth=(sid, token), timeout=10", "json=form, auth=(sid, token), timeout=10"),
    ("alerts.py", "sms goes to sms_to from sms_from", '{"To": self.s.sms_to, "From": self.s.sms_from,', '{"To": self.s.sms_from, "From": self.s.sms_to,'),
    ("alerts.py", "sms body is cut to twilio's limit", "[:SMS_MAX_CHARS]}", "}"),
    ("alerts.py", "sms auth token comes from the environment", 'secret_from_env("TWILIO_AUTH_TOKEN", self._env)', '"token"'),
    ("alerts.py", "sms needs both numbers", "if self.s.sms_to and self.s.sms_from:", "if True:"),
    ("alerts.py", "a 4xx from twilio is a problem", 'if resp.status_code >= 400:\n                    problems.append(f"sms: HTTP', 'if False:\n                    problems.append(f"sms: HTTP'),
    ("alerts.py", "a failed text is reported never raised", '            except Exception as exc:  # noqa: BLE001\n                problems.append(f"sms: {exc}")', '            except KeyboardInterrupt as exc:  # noqa: BLE001\n                problems.append(f"sms: {exc}")'),
    # -- the SES alert, the HTTP API (Modal) and the heartbeat file (Netlify)
    ("ses.py", "a subject is cut to one line", 'return " ".join(subject.split())[:SUBJECT_MAX]', "return subject[:SUBJECT_MAX]"),
    ("ses.py", "a subject is cut to 200 characters", 'return " ".join(subject.split())[:SUBJECT_MAX]', 'return " ".join(subject.split())'),
    ("ses.py", "both addresses are needed", "    if not settings.ses_to or not settings.ses_from:", "    if False:"),
    ("ses.py", "ses names its own error code", "raise SesError(f\"{err.get('Code', 'Error')}: {str(err.get('Message', ''))[:200]}\") from exc", 'raise SesError("ses failed") from exc'),
    ("alerts.py", "no ses alert without both addresses", "        if self.s.ses_to and self.s.ses_from:", "        if True:"),
    ("alerts.py", "a failed ses alert is reported", 'problems.append(f"ses: {exc}")', "pass"),
    ("api.py", "the api key is checked", "        if not hmac.compare_digest(x_api_key.encode(), api_key.encode()):", "        if False:"),
    ("api.py", "an empty api key is refused", "    if not api_key:", "    if False:"),
    ("api.py", "the docs pages are off", 'docs_url=None, redoc_url=None, openapi_url=None', 'docs_url=None, redoc_url=None, openapi_url="/openapi.json"'),
    ("api.py", "the kill switch flag reaches the rules", "cfg.strategy.watchlist, req.kill_engaged)", "cfg.strategy.watchlist, False)"),
    ("api.py", "symbols are upper cased", "risk.Proposal(req.proposal.symbol.upper(), req.proposal.side", "risk.Proposal(req.proposal.symbol, req.proposal.side"),
    ("api.py", "an alert reports its problems", '{"sent": not problems, "problems": problems}', '{"sent": True, "problems": problems}'),
    ("api.py", "an alert cannot name a recipient", 'class AlertIn(BaseModel):\n    model_config = ConfigDict(extra="forbid")', 'class AlertIn(BaseModel):\n    model_config = ConfigDict(extra="ignore")'),
    ("heartbeat.py", "the kill flag is reported", '"kill_engaged": kill_engaged,', '"kill_engaged": False,'),
    ("heartbeat.py", "the last event time is the ledger's", '"last_event_at": last["ts"] if last else None,', '"last_event_at": now.isoformat(timespec="seconds"),'),
    # -- several accounts: every account keeps its own gateway, kill switch, order ids and limits
    ("desk.py", "an account's own kill file blocks that account", "return self.account_kill_engaged() or self.global_kill_engaged()", "return self.global_kill_engaged()"),
    ("desk.py", "the global kill file blocks every account", "return self.account_kill_engaged() or self.global_kill_engaged()", "return self.account_kill_engaged()"),
    ("desk.py", "the account name is in the client order id", 'return f"{self.cfg.order_prefix}-{routine}-{today.isoformat()}-{symbol}-{side}"', 'return f"lb-{routine}-{today.isoformat()}-{symbol}-{side}"'),
    ("routines.py", "a crash in one account does not stop the others", "except Exception as exc:  # noqa: BLE001 - run() already logged and alerted this account's crash: carry on with the others", "except KeyboardInterrupt as exc:  # noqa: BLE001 - run() already logged and alerted this account's crash: carry on with the others"),
    ("routines.py", "the combined loss limit engages the global kill", "    kill_all(desks, reason, name)\n", "    pass\n"),
    ("routines.py", "the combined guard only looks while the market is open", '        if not desks[0].client.clock().get("is_open"):\n            return None', "        if False:\n            return None"),
    ("config.py", "each account has its own state folder", 'state_dir=self.state_dir / "accounts" / spec.name,', "state_dir=self.state_dir,"),
    ("config.py", "an account's override is applied", "        risk = replace(self.risk, **overrides)\n", "        risk = self.risk\n"),
    ("config.py", "an account's watchlist override is applied", "strategy = self.strategy if spec.watchlist is None else replace(self.strategy, watchlist=spec.watchlist)", "strategy = self.strategy"),
    ("config.py", "a key cannot be written where an environment variable name goes", "if not isinstance(value, str) or not ENV_NAME_RE.match(value):", "if not isinstance(value, str):"),
    ("config.py", "a mistyped account setting is refused", "        if unknown:\n", "        if False:\n"),
    ("risk.py", "the combined loss limit counts the limit itself", "<= -limit_pct\n\n\ndef stop_price", "< -limit_pct\n\n\ndef stop_price"),
    ("alerts.py", "an alert subject names its account", '            subject = f"[{self.account}] {subject}"', "            subject = subject"),
    ("runlog.py", "the run log row carries the account name", "            row[ACCOUNT_FIELD] = self.account", "            pass"),
    ("desk.py", "a single account is never labelled", 'return self.cfg.account_name if self.cfg.labelled else ""', "return self.cfg.account_name"),
    ("heartbeat.py", "the status file lists every account", '    beat["accounts"] = entries', "    pass"),
    ("standin.py", "a key only opens its own account with the right secret", '        if entry and entry[0] == self.headers.get("APCA-API-SECRET-KEY"):', "        if entry:"),
]


def run_suite(src: Path, tests: Path) -> bool:
    env = {**os.environ, "PYTHONPATH": str(src), "PYTHONDONTWRITEBYTECODE": "1"}
    done = subprocess.run([sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", str(tests)],
                          capture_output=True, text=True, env=env, cwd=tests.parent, check=False, timeout=240)
    return done.returncode == 0


def main() -> int:
    only = sys.argv[1:]  # optional substrings of "file: label" to run a slice of the list
    caught = survived = stale = 0
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "copy"
        shutil.copytree(ROOT, work, ignore=shutil.ignore_patterns(".venv", ".git", "__pycache__", ".pytest_cache", "state", ".ruff_cache", "*.egg-info"))
        src, tests = work / "src", work / "tests"
        if not run_suite(src, tests):
            print("the suite is red before any change: fix that first")
            return 2
        for fname, label, old, new in MUTANTS:
            if only and not any(o in f"{fname}: {label}" for o in only):
                continue
            path = src / "ledgerbell" / fname
            original = path.read_text(encoding="utf-8")
            if original.count(old) != 1:  # absent, or more than once so the first hit may not be the guard meant
                print(f"STALE   {fname}: {label} (anchor found {original.count(old)} times, it must be exactly once)")
                stale += 1
                continue
            path.write_text(original.replace(old, new, 1), encoding="utf-8")
            try:
                ok = run_suite(src, tests)
            finally:
                path.write_text(original, encoding="utf-8")
            if ok:
                survived += 1
                print(f"SURVIVED {fname}: {label}")
            else:
                caught += 1
                print(f"caught  {fname}: {label}")
    print(f"{caught + survived + stale} mutants: {caught} caught, {survived} survived, {stale} stale")
    return 0 if survived == 0 and stale == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
