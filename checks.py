"""Persistent search outcomes and health summaries for the SIN tracker."""

import csv
import os
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path

ANSWERED = {"priced", "no_match", "filtered"}


@dataclass(frozen=True)
class Check:
    checked_at: str  # scan start, UTC, shared with its price observations
    dest: str
    trip: str
    depart: str
    ret: str
    status: str
    issue: str = ""
    attempts: int = 1

    @property
    def key(self):
        return f"{self.dest}|{self.trip}|{self.depart}|{self.ret}"


def read_checks(path: Path) -> list[Check]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return [Check(**{**row, "attempts": int(row["attempts"])}) for row in csv.DictReader(f)]


def save_checks(path: Path, checks: list[Check], now: datetime, days: int) -> None:
    """Retain at least as much evidence as the live dashboard and digest use."""
    cutoff = now - timedelta(days=days)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=Check.__annotations__, lineterminator="\n")
        writer.writeheader()
        writer.writerows(asdict(c) for c in checks if datetime.fromisoformat(c.checked_at) >= cutoff)
    os.replace(tmp, path)


def current_quotes(history, checks):
    """Return latest visible prices and a separate list of failed rechecks.

    A later error cannot resurrect a withdrawn quote. Skipped rows carry no
    new evidence. Old price files without any check records still work.
    """
    latest = {}
    for o in history:
        if o.key not in latest or o.checked_at >= latest[o.key].checked_at:
            latest[o.key] = o
    failed, withdrawn = set(), set()
    for c in checks:
        if c.status == "skipped":
            continue
        old = latest.get(c.key)
        if not old or datetime.fromisoformat(c.checked_at) <= old.checked_at:
            continue
        if c.status == "error":
            failed.add(c.key)
        else:
            # A matching priced observation would have been the latest.
            # Its absence means the newer quote is no longer eligible.
            withdrawn.add(c.key)
    hidden = withdrawn | failed
    return ([o for k, o in latest.items() if k not in hidden],
            [o for k, o in latest.items() if k in failed and k not in withdrawn])


def summarize(checks, stopped, now, previous):
    counts = Counter(c.status for c in checks)
    planned = len(checks)
    completed = sum(counts[k] for k in ANSWERED)
    rate = completed / planned if planned else 0
    # No observations across the whole plan can also signal an upstream change.
    if rate < .70 or not counts["priced"]:
        status = "Unhealthy"
    elif rate < .90 or stopped:
        status = "Degraded"
    else:
        status = "Healthy"
    stamp = now.isoformat()
    return {
        "status": status, "planned": planned, "attempted": planned - counts["skipped"],
        "completed": completed, "found": counts["priced"], "errors": counts["error"],
        "filtered": counts["filtered"], "no_match": counts["no_match"],
        "skipped": counts["skipped"], "stopped": stopped,
        "retries": sum(max(0, c.attempts - 1) for c in checks),
        "issues": dict(Counter(c.issue for c in checks if c.status == "error")),
        "failed_dates": [c.key for c in checks if c.status == "error"][:6],
        "last_attempt": stamp,
        "last_success": stamp if status == "Healthy" else previous.get("last_success"),
        "last_fare": stamp if counts["priced"] else previous.get("last_fare"),
    }


def scan_summary(health):
    return (f"{health['status']} · {health['completed']}/{health['planned']} answered · "
            f"{health['found']} fares · {health['errors']} errors · "
            f"{health['skipped']} skipped · {health['retries']} retries")


def scan_cap(settings, state):
    levels = settings.get("scan_sizes", [179])
    if not levels or any(type(n) is not int or n <= 0 for n in levels) or levels != sorted(set(levels)):
        raise ValueError("scan_sizes must be a strictly increasing list of positive integers")
    return levels[min(max(int(state.get("level", 0)), 0), len(levels) - 1)]


def adjust_volume(settings, state, health):
    """Step up after several good scans, reduce volume on failures."""
    last = len(settings.get("scan_sizes", [179])) - 1
    level = min(max(int(state.get("level", 0)), 0), last)
    streak = state.get("healthy_streak", 0) + 1 if health["status"] == "Healthy" else 0
    if health["status"] == "Unhealthy" or health["stopped"]:
        level = 0
    elif health["status"] == "Degraded":
        level = max(0, level - 1)
    elif streak >= settings.get("healthy_runs_to_expand", 2):
        level, streak = min(last, level + 1), 0
    state.update(level=level, healthy_streak=streak)
