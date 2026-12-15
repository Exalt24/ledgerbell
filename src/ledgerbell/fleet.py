"""Several accounts under one install: building one Desk per account, and the combined read only view.

Every account gets its own Desk, so every order still passes through one risk gateway of its own account, with its own
ledger, its own KILL file and its own client_order_id prefix. Nothing here places an order. An account whose keys are
missing is kept as a member with an error, so it shows up in the combined view and never takes the others down.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import config as cfgmod
from .alerts import Notifier
from .alpaca import Account, AlpacaClient, Position
from .config import Config, ConfigError
from .desk import Desk
from .ledger import Ledger
from .marketdata import build_provider
from .runlog import RunLog


@dataclass
class Member:
    cfg: Config  # the per account Config (the plain Config when there is one account)
    desk: Desk | None
    error: str = ""  # why there is no desk: its keys are not set, say

    @property
    def name(self) -> str:
        return self.cfg.account_name


def make_desk(cfg: Config, key: str, secret: str) -> Desk:
    client = AlpacaClient(cfg, key, secret)
    runlog = None
    if cfg.airtable.enabled:
        runlog = RunLog(cfg.airtable.base_id, cfg.airtable.table, cfgmod.secret_from_env("AIRTABLE_TOKEN"), cfg.airtable.api_url)
    notifier = Notifier(cfg.alerts, account=cfg.account_name if cfg.labelled else "")
    return Desk(cfg, client, Ledger(cfg.ledger_file), notifier, data=build_provider(cfg, client), runlog=runlog)


def build_fleet(cfg: Config, env: dict[str, str] | None = None) -> list[Member]:
    """One member per account. With no `[[accounts]]` table that is one member on today's settings and today's APCA_* keys."""
    if not cfg.accounts:
        key, secret = cfgmod.credentials(env)  # a missing key is a config problem for the whole run, as it always was
        return [Member(cfg, make_desk(cfg, key, secret))]
    specs = {s.name: s for s in cfg.accounts}
    members: list[Member] = []
    for sub in cfg.per_account():
        try:
            key, secret = cfgmod.credentials_for(specs[sub.account_name], env)
            members.append(Member(sub, make_desk(sub, key, secret)))
        except ConfigError as exc:
            members.append(Member(sub, None, str(exc)))
    return members


def desks_of(members: list[Member]) -> list[Desk]:
    return [m.desk for m in members if m.desk is not None]


def last_run(rows: list[dict]) -> tuple[str, str, str] | None:
    """(routine, status, time) of the newest routine in a ledger, read from the events it already writes: done, skipped,
    crashed, or started when nothing followed its start line (it was interrupted)."""
    for i in range(len(rows) - 1, -1, -1):
        if rows[i]["event"] != "routine_start":
            continue
        name, seg = rows[i]["routine"], rows[i:]
        if any(e["event"] == "routine_crashed" for e in seg):
            status = "crashed"
        elif any(e["event"] == "skipped" and e["routine"] == name for e in seg):
            status = "skipped"
        else:
            status = "done" if len(seg) > 1 else "started"
        return name, status, rows[i]["ts"]
    return None


@dataclass
class AccountView:
    name: str
    mode: str  # paper, live or stand-in
    account: Account | None = None
    positions: list[Position] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    kill: dict | None = None
    kill_scope: str = ""  # "account", "global" or ""
    last: tuple[str, str, str] | None = None
    error: str = ""


def snapshot(member: Member, events: int = 40) -> AccountView:
    """Read one account: figures from its broker, activity from its own ledger. A broker that fails gives an error row, never an exception."""
    mode = "stand-in" if member.cfg.mode == "standin" else member.cfg.mode
    if member.desk is None:
        return AccountView(member.name, mode, error=member.error)
    desk = member.desk
    rows = desk.ledger.read()
    view = AccountView(
        member.name, mode, events=rows[-events:], kill=desk.kill_info(), last=last_run(rows),
        kill_scope="account" if desk.account_kill_engaged() else "global" if desk.global_kill_engaged() else "",
    )
    try:
        view.account, view.positions = desk.client.account(), desk.client.positions()
    except Exception as exc:  # noqa: BLE001 - one account's broker being down must not hide the others
        view.error = f"{type(exc).__name__}: {exc}"
    return view
