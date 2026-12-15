"""The heartbeat file the Netlify status function reads: when the bot last did anything, which routine, and whether the kill switch is engaged.

It holds no account figure, no symbol and no order, so it is safe to publish on a public site.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from .config import Config
from .ledger import Ledger


def build(rows: list[dict], kill_engaged: bool, mode: str, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    last = rows[-1] if rows else None
    return {
        "generated_at": now.isoformat(timespec="seconds"),
        "last_event_at": last["ts"] if last else None,
        "last_routine": last["routine"] if last else "",
        "kill_engaged": kill_engaged,
        "mode": mode,
    }


def build_many(entries: list[dict], global_kill: bool, mode: str, now: datetime | None = None) -> dict:
    """The same file for several accounts: the newest event of any account on top, then one line per account (name, last event, last
    routine, kill state). `kill_engaged` is true when the global kill or any account's own kill is on. Still no figure and no symbol."""
    beat = build([], False, mode, now)
    newest = max((e for e in entries if e["last_event_at"]), key=lambda e: e["last_event_at"], default=None)
    beat["last_event_at"] = newest["last_event_at"] if newest else None
    beat["last_routine"] = newest["last_routine"] if newest else ""
    beat["kill_engaged"] = global_kill or any(e["kill_engaged"] for e in entries)
    beat["accounts"] = entries
    return beat


def write(cfg: Config, out: Path, now: datetime | None = None) -> dict:
    if cfg.accounts:
        entries = []
        for sub in cfg.per_account():
            row = build(Ledger(sub.ledger_file).read(limit=1), sub.kill_file.exists(), cfg.mode, now)
            entries.append({"name": sub.account_name, "last_event_at": row["last_event_at"], "last_routine": row["last_routine"],
                            "kill_engaged": sub.kill_file.exists()})
        beat = build_many(entries, cfg.global_kill_file.exists(), cfg.mode, now)
    else:
        beat = build(Ledger(cfg.ledger_file).read(limit=1), cfg.kill_file.exists(), cfg.mode, now)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(beat, indent=2) + "\n", encoding="utf-8")
    return beat
