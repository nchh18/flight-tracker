#!/usr/bin/env python3
"""
SIN flight tracker.

Samples Google Flights fares out of Singapore with the free fast-flights
library, keeps a price history in data/prices.csv, builds a dashboard of the
cheapest fares per region (docs/index.html and DASHBOARD.md), and sends
Telegram alerts for deals plus a daily summary.

Designed to run every 8 hours on GitHub Actions (see .github/workflows), but
it runs anywhere with Python 3.11+.

Usage:
    python tracker.py                         search if due, update dashboard, send alerts
    python tracker.py --force                 search now, ignoring the schedule
    python tracker.py --dashboard             rebuild the dashboard from saved data only
    python tracker.py --status                show when it last ran
    python tracker.py --dry-run --limit 10    quick test: print messages, save nothing
"""

from __future__ import annotations

import sys

if sys.version_info < (3, 11):
    sys.exit("This script needs Python 3.11 or newer.")

import argparse
import csv
import html
import json
import os
import random
import re
import ssl
import statistics
import time
import tomllib
import traceback
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fast_flights import FlightQuery, Passengers, create_query

from checks import (ANSWERED, Check, adjust_volume, current_quotes, read_checks,
                    save_checks, scan_cap, scan_summary, summarize)
from fare_source import SearchError, airline_excluded, fetch_results
import backup_scan
import private_trips
import research
import site_data
import watch_key

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.toml"
SECRETS_PATH = ROOT / "secrets.toml"
DATA_DIR = ROOT / "data"
PRICES_PATH = DATA_DIR / "prices.csv"
CHECKS_PATH = DATA_DIR / "checks.csv"
STATE_PATH = DATA_DIR / "state.json"
LOG_PATH = DATA_DIR / "tracker.log"
LOCK_PATH = DATA_DIR / ".lock"
DOCS_DIR = ROOT / "docs"
DASHBOARD_HTML = DOCS_DIR / "index.html"
DASHBOARD_MD = ROOT / "DASHBOARD.md"

SGT = timezone(timedelta(hours=8))
EPOCH = datetime.min.replace(tzinfo=timezone.utc)
FIELDS = ["checked_at", "region", "dest", "trip", "depart", "return", "price", "airlines", "stops"]
TELEGRAM_LIMIT = 4000  # Telegram's hard cap is 4096 characters per message
MAX_CONSECUTIVE_ERRORS = 6
LOCK_MAX_AGE_HOURS = 2  # a lock older than this is left over from a crash
LOG_MAX_BYTES = 2_000_000

AIRPORT_NAMES = {
    "SIN": "Singapore",
    "BKK": "Bangkok", "DMK": "Bangkok Don Mueang", "HKT": "Phuket", "CNX": "Chiang Mai",
    "SGN": "Ho Chi Minh City", "HAN": "Hanoi", "DAD": "Da Nang",
    "HKG": "Hong Kong", "TPE": "Taipei",
    "PEK": "Beijing", "PVG": "Shanghai", "CAN": "Guangzhou", "SZX": "Shenzhen",
    "HND": "Tokyo Haneda", "NRT": "Tokyo Narita", "KIX": "Osaka", "FUK": "Fukuoka", "CTS": "Sapporo",
    "ICN": "Seoul", "PUS": "Busan",
    "SYD": "Sydney", "MEL": "Melbourne", "BNE": "Brisbane", "PER": "Perth",
    "AKL": "Auckland", "CHC": "Christchurch",
    "LIS": "Lisbon", "OPO": "Porto", "MAD": "Madrid", "BCN": "Barcelona", "CDG": "Paris", "NCE": "Nice",
    "DUB": "Dublin", "AMS": "Amsterdam", "BRU": "Brussels", "FRA": "Frankfurt", "MUC": "Munich",
    "LUX": "Luxembourg", "FCO": "Rome", "MXP": "Milan", "ATH": "Athens", "ZAG": "Zagreb",
    "DBV": "Dubrovnik", "LJU": "Ljubljana", "VIE": "Vienna", "PRG": "Prague", "BUD": "Budapest",
    "CPH": "Copenhagen", "ARN": "Stockholm", "HEL": "Helsinki", "KEF": "Reykjavik", "OSL": "Oslo",
    "LHR": "London", "IST": "Istanbul",
    "DUS": "Düsseldorf", "CGN": "Cologne / Bonn", "STR": "Stuttgart", "BER": "Berlin",
    "HAM": "Hamburg", "SXB": "Strasbourg", "ZRH": "Zurich", "BSL": "Basel",
    "WAW": "Warsaw", "WRO": "Wrocław", "KRK": "Kraków", "SZG": "Salzburg",
    "LAX": "Los Angeles", "SFO": "San Francisco", "JFK": "New York", "SEA": "Seattle",
}

try:  # use certifi's certificates if available (fixes HTTPS on python.org builds for macOS)
    import certifi

    SSL_CTX = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    SSL_CTX = ssl.create_default_context()

try:  # keep emoji from crashing older Windows consoles (no-op under pythonw)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def log(msg: str) -> None:
    """Print, and append to data/tracker.log (the scheduled runs have no console)."""
    try:
        print(msg, flush=True)
    except Exception:
        pass
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(msg + "\n")
    except OSError:
        pass


def trim_log() -> None:
    try:
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > LOG_MAX_BYTES:
            tail = LOG_PATH.read_bytes()[-LOG_MAX_BYTES // 2 :]
            LOG_PATH.write_bytes(tail[tail.find(b"\n") + 1 :])
    except OSError:
        pass


# --------------------------------------------------------------------------- data


@dataclass
class Obs:
    """One observed fare: the cheapest result for a route and set of dates."""

    checked_at: datetime
    region: str
    dest: str
    trip: str  # "ow" (one-way) or "rt" (round trip)
    depart: date
    ret: date | None
    price: int
    airlines: str
    stops: int

    @property
    def key(self) -> str:
        return f"{self.dest}|{self.trip}|{self.depart}|{self.ret or ''}"

    def to_row(self) -> dict:
        return {
            "checked_at": self.checked_at.isoformat(),
            "region": self.region,
            "dest": self.dest,
            "trip": self.trip,
            "depart": self.depart.isoformat(),
            "return": self.ret.isoformat() if self.ret else "",
            "price": self.price,
            "airlines": self.airlines,
            "stops": self.stops,
        }

    @classmethod
    def from_row(cls, r: dict) -> "Obs":
        return cls(
            checked_at=datetime.fromisoformat(r["checked_at"]),
            region=r["region"],
            dest=r["dest"],
            trip=r["trip"],
            depart=date.fromisoformat(r["depart"]),
            ret=date.fromisoformat(r["return"]) if r["return"] else None,
            price=int(r["price"]),
            airlines=r["airlines"],
            stops=int(r["stops"]),
        )


@dataclass
class Deal:
    obs: Obs
    reasons: list[str]
    score: float  # price relative to typical (or target); lower is better


TRIP_CODES = {"one-way": "ow", "oneway": "ow", "ow": "ow", "return": "rt", "round-trip": "rt", "rt": "rt"}
TRIP_NAMES = {"ow": "One-way", "rt": "Return"}


def region_trips(region: dict) -> list[str]:
    """Trip types searched for a region, from its `trips` setting (default: return only)."""
    codes = [TRIP_CODES[t.lower()] for t in region.get("trips", ["return"]) if t.lower() in TRIP_CODES]
    return list(dict.fromkeys(codes)) or ["rt"]


def week_key(dest: str, trip: str, d: date) -> str:
    y, w, _ = d.isocalendar()
    return f"{dest}|{trip}|{y}-W{w:02d}"


def load_config(path: Path = CONFIG_PATH) -> dict:
    """Load config.toml. Each region inherits any settings from its [groups.<name>] block."""
    with open(path, "rb") as f:
        cfg = tomllib.load(f)
    groups = cfg.get("groups", {})
    for rk, region in cfg.get("regions", {}).items():
        group = groups.get(region.get("group", ""), {})
        merged = {k: v for k, v in group.items() if k != "label"}
        merged.update(region)
        merged["group_label"] = group.get("label", "")
        cfg["regions"][rk] = merged
    return cfg


def is_excluded(cfg: dict, airlines: str) -> bool:
    """True if any airline on the itinerary is on the exclude_airlines list."""
    return airline_excluded(cfg, airlines)


def load_history(path: Path = PRICES_PATH) -> list[Obs]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return [Obs.from_row(r) for r in csv.DictReader(f)]


def save_history(history: list[Obs], now: datetime, keep_days: int | None = None, path: Path = PRICES_PATH) -> None:
    cutoff = research.cutoff(now) if keep_days is None else now - timedelta(days=keep_days)
    rows = sorted((o for o in history if o.checked_at >= cutoff), key=lambda o: o.checked_at)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(o.to_row() for o in rows)
    os.replace(tmp, path)  # atomic, so a crash can't leave a half-written file


def load_state(path: Path = STATE_PATH) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def save_state(state: dict, path: Path = STATE_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def acquire_lock() -> bool:
    """Stop two copies running at once (e.g. a manual run during a scheduled one)."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if LOCK_PATH.exists() and time.time() - LOCK_PATH.stat().st_mtime > LOCK_MAX_AGE_HOURS * 3600:
        LOCK_PATH.unlink(missing_ok=True)
    try:
        fd = os.open(LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    os.write(fd, str(os.getpid()).encode())
    os.close(fd)
    return True


def release_lock() -> None:
    LOCK_PATH.unlink(missing_ok=True)


def get_secret(name: str) -> str:
    """Read from an environment variable first, then from secrets.toml."""
    value = os.environ.get(name, "").strip()
    if value:
        return value
    if SECRETS_PATH.exists():
        with open(SECRETS_PATH, "rb") as f:
            return str(tomllib.load(f).get(name.lower(), "")).strip()
    return ""


# ----------------------------------------------------------------- google flights


def build_query(cfg: dict, dest: str, depart: date, ret: date | None):
    s = cfg["search"]
    dest, _, back = dest.partition("-")
    legs = [FlightQuery(date=depart.isoformat(), from_airport=s["origin"], to_airport=dest)]
    if ret:
        legs.append(FlightQuery(date=ret.isoformat(), from_airport=back or dest, to_airport=s["origin"]))
    return create_query(
        flights=legs,
        trip=("multi-city" if back and back != dest else "round-trip") if ret else "one-way",
        seat=s.get("cabin", "economy"),
        passengers=Passengers(adults=int(s.get("adults", 1))),
        currency=s.get("currency", "SGD"),
        language="en",
        max_stops=s.get("max_stops"),
        checked_bags=int(s.get("checked_bags", 0)),
        hide_separate_and_self_transfer=bool(s.get("hide_self_transfer", True)),
    )


def flights_url(query) -> str:
    return "https://www.google.com/travel/flights/search?" + urllib.parse.urlencode(query.params())


FILTERED = object()


def search_cheapest(cfg: dict, dest: str, depart: date, ret: date | None):
    """A return quote includes the price for both directions but only outbound details."""
    results = fetch_results(build_query(cfg, dest, depart, ret))
    def record(eligible=(), best=None):
        if "_research" in cfg:
            arrival, _, back = dest.partition("-")
            cfg["_research"].append(research.capture(cfg, arrival, depart, ret, results,
                                                      eligible, best, cfg["_when"], back or None))
    if not results:
        record()
        return None
    priced = [f for f in results if type(f.price) is int and f.price > 0]
    if not priced:
        raise SearchError("incomplete")
    metadata = getattr(results, "metadata", None)
    eligible = [f for f in priced if f.airlines and f.flights and
                not airline_excluded(cfg, ", ".join(f.airlines), metadata=metadata)]
    carrier = cfg["search"].get("airline", "").strip().casefold()
    stops = cfg["search"].get("max_stops")
    eligible = [f for f in eligible if carrier in ", ".join(f.airlines).casefold()
                and (stops is None or len(f.flights) - 1 <= stops)]
    if not eligible:
        if any(not f.airlines or not f.flights for f in priced):
            raise SearchError("incomplete")
        record()
        return FILTERED
    best = min(eligible, key=lambda f: f.price)
    record(eligible, best)
    return best.price, ", ".join(best.airlines), max(len(best.flights) - 1, 0)


# ----------------------------------------------------------------------- planning


def plan_searches(
    cfg: dict, history: list[Obs], checked: dict, now: datetime, today: date, rng: random.Random
) -> list[tuple]:
    """Pick which (destination, dates) to search this run.

    Departure dates are grouped into calendar weeks. Each run explores the weeks
    that have gone longest without a check for that destination (including
    checks that found no flights), so the whole window gets covered over time.
    Optionally, one search per destination re-checks the cheapest dates found recently.
    """
    s = cfg["search"]
    first = today + timedelta(days=int(s["days_ahead_min"]))
    last = today + timedelta(days=int(s["days_ahead_max"]))
    weeks: dict[tuple, list[date]] = defaultdict(list)
    d = first
    while d <= last:
        weeks[d.isocalendar()[:2]].append(d)
        d += timedelta(days=1)

    last_checked: dict[str, datetime] = {k: datetime.fromisoformat(v) for k, v in checked.items()}
    latest: dict[str, Obs] = {}
    recent = now - timedelta(days=7)
    for o in history:
        wk = week_key(o.dest, o.trip, o.depart)
        if o.checked_at > last_checked.get(wk, EPOCH):
            last_checked[wk] = o.checked_at
        if o.checked_at >= recent and first <= o.depart <= last:
            if o.key not in latest or o.checked_at > latest[o.key].checked_at:
                latest[o.key] = o
    best: dict[tuple, Obs] = {}
    for o in latest.values():
        k = (o.dest, o.trip)
        if k not in best or o.price < best[k].price:
            best[k] = o

    plan = []
    for region_key, region in cfg["regions"].items():
        lengths = region.get("trip_lengths") or [7]
        for dest in region["airports"]:
            samples = {
                "ow": int(region.get("one_way_samples", s.get("one_way_samples", 3))),
                "rt": int(region.get("round_trip_samples", s.get("round_trip_samples", 3))),
            }
            for trip in region_trips(region):
                n = samples[trip]
                picks: list[tuple] = []
                if n >= 2 and s.get("recheck_best", True) and (dest, trip) in best:
                    b = best[(dest, trip)]
                    if not b.ret or b.ret <= last:
                        picks.append((b.depart, b.ret))
                order = sorted(
                    weeks,
                    key=lambda w: (last_checked.get(week_key(dest, trip, weeks[w][0]), EPOCH), rng.random()),
                )
                for w in order:
                    if len(picks) >= n:
                        break
                    if trip == "rt":
                        options = [(d, d + timedelta(days=nights)) for d in weeks[w] for nights in lengths
                                   if (last - d).days >= nights]
                        if not options:
                            continue
                        dep, ret = rng.choice(options)
                    else:
                        dep, ret = rng.choice(weeks[w]), None
                    if (dep, ret) not in picks:
                        picks.append((dep, ret))
                plan.extend((region_key, dest, trip, dep, ret) for dep, ret in picks)
    rng.shuffle(plan)
    return plan


def choose_batch(plan, recent, checks, limit):
    """Guarantee rotation at reduced volume and reserve slots for recent lows."""
    # Prefer a recent best quote on its own route. Rotate the other slots by
    # least recent attempt, so failed routes do not monopolize a small scan.
    attempts, routes = {}, {}
    for c in checks:
        if c.status != "skipped":
            attempts[c.key] = c.checked_at
            routes[c.dest, c.trip] = c.checked_at
    best = {o.key for o in recent}
    rechecks, explore = [], []
    for item in plan:
        _, dest, trip, dep, ret = item
        key = f"{dest}|{trip}|{dep}|{ret or ''}"
        if key in best:
            rechecks.append((attempts.get(key, ""), item))
        else:
            explore.append((routes.get((dest, trip), ""), item))
    # Ties remain shuffled by plan_searches. Interleave rechecks with
    # exploration, rotating through one date per airport/trip each round.
    groups = defaultdict(list)
    for _, item in sorted(explore, key=lambda pair: pair[0]):
        groups[item[1:3]].append(item)
    fresh = [batch[i] for i in range(max(map(len, groups.values()), default=0))
             for batch in groups.values() if i < len(batch)]
    repeat = [x for _, x in sorted(rechecks, key=lambda pair: pair[0])]
    selected = []
    while (fresh or repeat) and len(selected) < limit:
        want_repeat = len(selected) % 3 == 0
        pool = repeat if repeat and (want_repeat or not fresh) else fresh
        selected.append(pool.pop(0))
    return selected


def run_searches(cfg: dict, plan: list[tuple], now: datetime, search_fn=None,
                 sleep=time.sleep, clock=time.monotonic):
    """One final outcome per planned query, including any skipped tail."""
    search_fn = search_fn or search_cheapest
    settings = cfg["search"]
    lo, hi = settings.get("delay_seconds", [2.0, 5.0])
    retries = min(2, max(0, int(settings.get("max_retries", 1))))
    backoff = min(30, max(1, float(settings.get("backoff_seconds", 5))))
    # Reserve time to save the partial scan and deliver a status update.
    deadline = clock() + 35 * 60
    found, checks = [], []
    stop_reason, consecutive = "", 0
    for i, (region, dest, trip, dep, ret) in enumerate(plan, 1):
        key = (now.isoformat(), dest, trip, dep.isoformat(), ret.isoformat() if ret else "")
        if not stop_reason and clock() >= deadline:
            stop_reason = "time_budget"
        if stop_reason:
            checks.append(Check(*key, "skipped", stop_reason, 0))
            continue
        if i > 1:
            sleep(random.uniform(lo, hi))
        private = region == "_private"
        label = f"[{i}/{len(plan)}] " + ("watch" if private else
                f"{dest} {trip.upper()} {dep}{' to ' + str(ret) if ret else ''}")
        query_cfg = cfg
        if private:
            options = private_trips.settings(cfg["_watches"], (region, dest, trip, dep, ret))
            query_cfg = {**cfg, "search": {**settings, **options}, "_research": cfg["_watch_records"]}
        for attempt in range(1, retries + 2):
            try:
                result = search_fn(query_cfg, dest, dep, ret)
            except SearchError as exc:
                if exc.retryable and attempt <= retries and clock() < deadline:
                    log(f"{label}: retry {attempt} ({exc.kind})")
                    sleep(backoff * 2 ** (attempt - 1))
                    continue
                issue, detail = exc.kind, str(exc)
            except Exception as exc:
                # Keep URLs, page bodies and credentials out of public Actions logs.
                frame = traceback.extract_tb(exc.__traceback__)[-1]
                issue, detail = "unexpected", f"{type(exc).__name__} at {frame.name}:{frame.lineno}"
            else:
                consecutive = 0
                if result is None:
                    status = "no_match"
                elif result is FILTERED:
                    status = "filtered"
                else:
                    price, airlines, stops = result
                    found.append(Obs(now, region, dest, trip, dep, ret, int(price), airlines, int(stops)))
                    status = "priced"
                checks.append(Check(*key, status, attempts=attempt))
                log(f"{label}: {status}" + (f" {price} | {airlines} | {stops} stop(s)" if status == "priced" and not private else ""))
                break
            consecutive += 1
            checks.append(Check(*key, "error", issue, attempt))
            log(f"{label}: ERROR {issue}" + ("" if private else f" ({detail})"))
            if issue in {"verification", "rate_limit", "blocked"}:
                stop_reason = issue
            elif consecutive >= MAX_CONSECUTIVE_ERRORS:
                stop_reason = "consecutive_errors"
            break
    if stop_reason:
        log(f"Stopped: {stop_reason}. Remaining searches were skipped.")
    return found, checks, stop_reason


def prepare_history(cfg: dict, history: list[Obs], state: dict) -> tuple[list[Obs], int]:
    """Filter views, never rewrite or discard disallowed historical observations."""
    airport_region = {a: rk for rk, r in cfg["regions"].items() for a in r["airports"]}
    kept, blocked, allowed = [], set(), set()
    for o in history:
        if is_excluded(cfg, o.airlines):
            blocked.add((o.key, o.price))
            continue
        allowed.add((o.key, o.price))
        o.region = airport_region.get(o.dest, o.region)
        kept.append(o)
    alerts = state.get("alerted", {})
    for key, price in blocked - allowed:
        if alerts.get(key) == price:
            del alerts[key]
    signature = "|".join(sorted(n.strip().lower() for n in cfg["search"].get("exclude_airlines", [])))
    if state.get("airline_filter") != signature:
        state["checked"] = {}
        state["airline_filter"] = signature
    return kept, len(history) - len(kept)


def visible_history(cfg, raw, checks, now, today):
    # Select the latest observation BEFORE filtering, so a disallowed newer
    # quote never revives an earlier eligible price on the same dates.
    visible, pending = current_quotes(raw, checks)
    cutoff = now - timedelta(days=cfg.get("dashboard", {}).get("lookback_days", 7))

    def eligible(o):
        region = cfg["regions"].get(o.region)
        return (region and o.dest in region["airports"] and o.trip in region_trips(region)
                and o.depart > today and not is_excluded(cfg, o.airlines))

    cfg["_unverified"] = [o for o in pending if o.checked_at >= cutoff and eligible(o)]
    return [o for o in visible if eligible(o)]


def baselines(history: list[Obs], now: datetime, days: int, min_samples: int) -> dict[tuple, float]:
    """Typical (median) price per (destination, trip type) over the last `days` days."""
    cutoff = now - timedelta(days=days)
    latest: dict[str, Obs] = {}
    for o in history:
        if o.checked_at >= cutoff and (o.key not in latest or o.checked_at > latest[o.key].checked_at):
            latest[o.key] = o  # re-checks of the same dates count once
    groups: dict[tuple, list[int]] = defaultdict(list)
    for o in latest.values():
        groups[(o.dest, o.trip)].append(o.price)
    return {k: statistics.median(v) for k, v in groups.items() if len(v) >= min_samples}


def find_deals(cfg: dict, new_obs: list[Obs], base: dict, alerted: dict) -> list[Deal]:
    a = cfg["alerts"]
    drop = a.get("drop_pct", 25) / 100
    redrop = a.get("realert_drop_pct", 5) / 100
    deals = []
    for o in new_obs:
        region = cfg["regions"][o.region]
        target = region.get("one_way_target" if o.trip == "ow" else "round_trip_target", 0) or 0
        typical = base.get((o.dest, o.trip))
        reasons = []
        if typical and o.price <= typical * (1 - drop):
            reasons.append(f"{round((1 - o.price / typical) * 100)}% below the typical {money(cfg, typical)}")
        if target and o.price <= target:
            reasons.append(f"under your {money(cfg, target)} target")
        if not reasons:
            continue
        prev = alerted.get(o.key)
        if prev is not None and o.price > prev * (1 - redrop):
            continue  # already alerted at about this price
        score = o.price / typical if typical else o.price / target
        deals.append(Deal(o, reasons, score))
    deals.sort(key=lambda x: x.score)
    return deals[: int(a.get("max_alerts_per_run", 8))]


# ------------------------------------------------------------------------ messages


def esc(text) -> str:
    return html.escape(str(text), quote=True)


def money(cfg: dict, amount: float) -> str:
    cur = cfg["search"].get("currency", "SGD")
    return f"{'S$' if cur == 'SGD' else cur + ' '}{amount:,.0f}"


def place(cfg: dict, code: str) -> str:
    name = {**AIRPORT_NAMES, **cfg.get("names", {})}.get(code)
    return f"{name} ({code})" if name else code


def fmt_date(d: date, today: date) -> str:
    return f"{d:%a} {d.day} {d:%b}" + (f" {d.year}" if d.year != today.year else "")


def fmt_dates(o: Obs, today: date) -> str:
    if not o.ret:
        return fmt_date(o.depart, today)
    if (o.depart.year, o.depart.month) == (o.ret.year, o.ret.month):
        span = f"{o.depart.day}–{o.ret.day} {o.ret:%b}"
    else:
        span = f"{o.depart.day} {o.depart:%b} – {o.ret.day} {o.ret:%b}"
    if o.ret.year != today.year:
        span += f" {o.ret.year}"
    return f"{span} ({(o.ret - o.depart).days}d)"


def stops_text(n: int) -> str:
    return "direct" if n == 0 else f"{n} stop" + ("s" if n > 1 else "")


def link(cfg: dict, o: Obs, text: str) -> str:
    url = flights_url(build_query(cfg, o.dest, o.depart, o.ret))
    return f'<a href="{esc(url)}">{esc(text)}</a>'


def format_deals(cfg: dict, deals: list[Deal], today: date) -> str:
    origin = cfg["search"]["origin"]
    blocks = []
    for d in deals:
        o = d.obs
        kind = "Round trip" if o.ret else "One-way"
        blocks.append(
            f"🔥 <b>{esc(origin)} → {esc(place(cfg, o.dest))}</b>\n"
            f"{kind} · {_message_dates(o, today)}\n"
            f"<b>{esc(money(cfg, o.price))}</b> · {esc(_flight_details(o))}\n"
            f"<i>{esc(' · '.join(d.reasons))}</i>\n"
            f"{link(cfg, o, 'Open in Google Flights')}"
        )
    return "\n\n".join(blocks)


def _message_dates(o: Obs, today: date) -> str:
    if o.ret and o.depart.year != o.ret.year:
        return f"{o.depart:%d %b %Y} – {o.ret:%d %b %Y} ({(o.ret - o.depart).days}d)"
    return fmt_dates(o, today)


def _flight_details(o: Obs) -> str:
    details = f"{o.airlines}, {stops_text(o.stops)}"
    return f"Outbound {details} · return unverified" if o.ret else details


def region_groups(cfg: dict) -> list[tuple[str, list[str]]]:
    """[(group label, [region keys])] in config order."""
    out: dict[str, list[str]] = {}
    for rk, region in cfg["regions"].items():
        out.setdefault(region.get("group_label", ""), []).append(rk)
    return list(out.items())


def dest_label(cfg: dict, o: Obs) -> str:
    """'Japan, Osaka' or just 'Hong Kong' when the city and region share a name."""
    region = cfg["regions"].get(o.region, {}).get("label", o.region)
    city = {**AIRPORT_NAMES, **cfg.get("names", {})}.get(o.dest, o.dest)
    return region if city == region else f"{region}, {city}"


def format_digest(cfg: dict, history: list[Obs], now: datetime, today: date, base: dict, run_info: str) -> str:
    hours = int(cfg["alerts"].get("digest_lookback_hours", 72))
    cutoff = now - timedelta(hours=hours)
    latest: dict[str, Obs] = {}
    for o in history:
        region = cfg["regions"].get(o.region)
        if not region or o.dest not in region["airports"] or o.trip not in region_trips(region):
            continue
        if o.checked_at >= cutoff and o.depart > today:
            if o.key not in latest or o.checked_at > latest[o.key].checked_at:
                latest[o.key] = o
    best: dict[tuple, Obs] = {}
    for o in latest.values():
        k = (o.region, o.trip)
        if k not in best or o.price < best[k].price:
            best[k] = o

    def line(o: Obs, extra: str = "") -> str:
        return (
            f"{link(cfg, o, money(cfg, o.price))} {esc(dest_label(cfg, o))} · {_message_dates(o, today)}{extra}\n"
            f"{esc(_flight_details(o))} · {o.checked_at.astimezone(SGT):%d %b %H:%M} SGT"
        )

    s = cfg["search"]
    blocks = [
        f"☀️ <b>Cheapest fares from {esc(s['origin'])}</b>\n"
        f"<i>Seen in the last {hours}h · {esc(s.get('cabin', 'economy'))} · tap a price to open it</i>"
    ]
    for label, keys in region_groups(cfg):
        rows = sorted((best[(k, "rt")] for k in keys if (k, "rt") in best), key=lambda o: o.price)
        if rows:
            title = "Return" + (f", {label}" if label else "")
            blocks.append("\n".join([f"<b>{esc(title)}</b>"] + [line(o) for o in rows]))
    one_way = sorted((o for (k, t), o in best.items() if t == "ow"), key=lambda o: o.price)[:5]
    if one_way:
        blocks.append("\n".join(["<b>One-way, cheapest 5</b>"] + [line(o) for o in one_way]))

    drops = sorted(
        ((o.price / base[(o.dest, o.trip)], o) for o in latest.values() if (o.dest, o.trip) in base),
        key=lambda x: x[0],
    )
    drops = [(r, o) for r, o in drops if r <= 0.85][:5]
    if drops:
        lines = ["📉 <b>Furthest below typical</b>"]
        for r, o in drops:
            kind = "return" if o.ret else "one-way"
            lines.append(line(o, f" · {kind}, {round((1 - r) * 100)}% below typical"))
        blocks.append("\n".join(lines))

    if len(blocks) == 1:
        blocks.append(f"No eligible quotes in the last {hours}h. Check scan coverage on the dashboard.")
    url = cfg.get("dashboard", {}).get("url", "").strip()
    if url:
        blocks.append(f'<a href="{esc(url)}">Open the dashboard</a> for fares and scan coverage')
    if cfg.get("_health"):
        status, coverage, _, _ = _scan_summary(cfg)
        blocks.insert(1, f"<b>{esc(status)} scan</b> · {esc(coverage)}")
    blocks.append(f"<i>{esc(run_info)}</i>")
    return "\n\n".join(blocks)


# ----------------------------------------------------------------------- dashboard

DASHBOARD_CSS = """
:root {
  --paper: #f2f4f8; --surface: #ffffff; --ink: #17223b; --muted: #5b6477; --line: #d9dee8;
  --accent: #5b2e91; --accent-soft: #efe8f8; --deal: #16704e; --deal-soft: #e2f2ea;
  --display: "Barlow Condensed", "Arial Narrow", "Roboto Condensed", system-ui, sans-serif;
  --text: "Barlow", system-ui, -apple-system, "Segoe UI", sans-serif;
  color-scheme: light;
}
@media (prefers-color-scheme: dark) {
  :root {
    --paper: #0f1420; --surface: #161d2c; --ink: #e6e9f1; --muted: #98a1b4; --line: #273146;
    --accent: #c4a7f2; --accent-soft: #2a2242; --deal: #74d3a8; --deal-soft: #15302a;
    color-scheme: dark;
  }
}
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0; background: var(--paper); color: var(--ink); font: 400 1rem/1.5 var(--text);
  padding: env(safe-area-inset-top, 0px) env(safe-area-inset-right, 0px)
           env(safe-area-inset-bottom, 0px) env(safe-area-inset-left, 0px);
}
.top, nav, main, footer { max-width: 56rem; margin: 0 auto; padding: 0 1.25rem; }
.top { padding-top: 2.5rem; }
h1 { font: 700 clamp(2.75rem, 9vw, 4.5rem)/0.95 var(--display); letter-spacing: -0.01em; margin: 0; }
.updated { color: var(--muted); margin: .6rem 0 0; max-width: 40rem; }
.scan { margin-top: 1rem; background: var(--surface); border-left: .3rem solid var(--muted);
        border-radius: .35rem; padding: .8rem 1rem; overflow-wrap: anywhere; }
.scan[data-status="Healthy"] { border-color: var(--deal); }
.scan[data-status="Degraded"] { border-color: #d69126; }
.scan[data-status="Unhealthy"] { border-color: #d2534e; }
.scan p { margin: .2rem 0 0; }
.scan .muted, .note { font-size: .9rem; }
.note { color: var(--muted); margin: .5rem 0; }
.pending { margin: 1rem 0; padding: .3rem .8rem; background: var(--surface); border-radius: .5rem; }
.pending ul { padding-left: 1.25rem; font-size: .92rem; }
.pending li + li { margin-top: .6rem; }
nav { margin-top: 2rem; }
.nav-title { font-weight: 600; margin: 0 0 .75rem; }
.index { list-style: none; margin: 0; padding: 0; display: grid;
         grid-template-columns: repeat(auto-fill, minmax(9rem, 1fr)); gap: .5rem; }
.index a { display: flex; flex-direction: column; height: 100%; padding: .6rem .75rem;
           border: 1px solid var(--line); border-radius: .5rem; background: var(--surface);
           color: inherit; text-decoration: none; }
.index a:hover { border-color: var(--accent); }
.chip-name { font-weight: 500; }
.chip-price { font: 700 1.4rem/1.1 var(--display); color: var(--accent); margin-top: .1rem; }
.chip-kind { font-size: .8rem; color: var(--muted); }
.group-title { font-size: .9rem; color: var(--muted); margin: 1.1rem 0 .45rem; }
.nav-title + .group-title { margin-top: 0; }
section { margin-top: 3rem; scroll-margin-top: 1rem; }
h2 { font: 700 2rem/1.1 var(--display); margin: 0; padding-bottom: .35rem; border-bottom: 3px solid var(--ink); }
h3 { font-weight: 600; font-size: 1rem; color: var(--muted); margin: 1.25rem 0 0; }
.fares { list-style: none; margin: 0; padding: 0; }
.fares li + li { border-top: 1px solid var(--line); }
.fare { display: grid; grid-template-columns: 6.25rem 1fr auto; gap: 1rem; align-items: center;
        padding: .9rem .25rem; color: inherit; text-decoration: none; }
.fare:hover .price { text-decoration: underline; text-underline-offset: .15em; }
.code { font: 700 2.4rem/1 var(--display); }
.info { display: flex; flex-direction: column; min-width: 0; }
.city { font-weight: 600; }
.when, .how { color: var(--muted); font-size: .92rem; }
.nights { white-space: nowrap; margin-left: .35rem; padding: 0 .4rem; border-radius: .25rem;
          background: var(--accent-soft); color: var(--ink); font-size: .8rem; }
.cost { display: flex; flex-direction: column; align-items: flex-end; text-align: right; }
.price { font: 700 1.9rem/1 var(--display); color: var(--accent); }
.deal { margin-top: .3rem; padding: .05rem .45rem; border-radius: .25rem; background: var(--deal-soft);
        color: var(--deal); font-size: .8rem; font-weight: 600; white-space: nowrap; }
.age { margin-top: .25rem; color: var(--muted); font-size: .83rem; }
.empty { color: var(--muted); margin: .75rem 0; }
details { margin-top: .5rem; }
summary { cursor: pointer; color: var(--accent); font-weight: 500; padding: .35rem 0; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: .92rem; }
th { text-align: left; font-weight: 600; color: var(--muted); }
th, td { padding: .45rem .75rem .45rem 0; border-bottom: 1px solid var(--line); white-space: nowrap; }
.num { text-align: right; padding-right: 0; }
td a { color: var(--accent); font-weight: 600; }
.muted { color: var(--muted); }
footer { margin: 3.5rem auto 2.5rem; color: var(--muted); font-size: .88rem; }
a:focus-visible { outline: 3px solid var(--accent); outline-offset: 2px; border-radius: .25rem; }
@media (max-width: 34rem) {
  .top, nav, main, footer { padding-inline: .9rem; }
  .top { padding-top: 1.5rem; }
  .index { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .index, .info { overflow-wrap: anywhere; }
  .fare { grid-template-columns: auto 1fr; gap: .5rem; }
  .info { grid-row: 2; grid-column: 1 / -1; }
  .cost { flex-flow: row wrap; justify-content: flex-end; gap: .2rem .4rem; }
  .age { flex-basis: 100%; margin: 0; }
  .code { font-size: 1.55rem; }
  .price { font-size: 1.5rem; }
}
"""


def _sgt_stamp(t: datetime | str | None) -> str:
    if not t:
        return "unknown"
    try:
        value = datetime.fromisoformat(t) if isinstance(t, str) else t
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(SGT).strftime("%d %b %Y %H:%M SGT")
    except (ValueError, AttributeError):
        return "unknown"


def ago(now: datetime, t: datetime) -> str:
    """Use a fixed timestamp because generated dashboards can outlive a failed scan."""
    return _sgt_stamp(t)


def _scan_summary(cfg: dict) -> tuple[str, str, str, str]:
    """Shared copy for HTML, Markdown and Telegram. Older snapshots omit some metrics."""
    health = cfg.get("_health") or {}
    status = health.get("status") or "Unknown"
    counts = []
    for name, label in (("planned", "planned"), ("attempted", "attempted"), ("completed", "answered"),
                        ("found", "fares"), ("errors", "errors"), ("skipped", "skipped")):
        if health.get(name) is not None:
            counts.append(f"{health[name]} {label}")
    if any(health.get(k) is None for k in ("planned", "attempted", "completed")):
        counts.insert(0, "Coverage unknown")
    times = " · ".join(f"{label} {_sgt_stamp(health.get(k))}" for k, label in (
        ("last_attempt", "Last attempt"), ("last_success", "Last healthy scan"), ("last_fare", "Latest fare")
    ))
    labels = {"verification": "Google requested verification or restricted access",
              "rate_limit": "Google requested fewer searches",
              "incomplete": "Incomplete price data", "parse": "Unrecognised response",
              "legacy_index_error": "Missing result fields", "legacy_missing_script": "Missing result scripts"}
    problems = " · ".join(f"{labels.get(k, k.replace('_', ' '))} ({n})"
                         for k, n in (health.get("issues") or {}).items() if n)
    return status, " · ".join(counts), times, problems


def manual_checks(cfg, today):
    """Make failed searches reproducible without treating them as priced quotes."""
    for key in cfg.get("_health", {}).get("failed_dates", []):
        dest, trip, dep, ret = key.split("|")
        depart = date.fromisoformat(dep)
        if depart <= today:
            continue
        end = date.fromisoformat(ret) if ret else None
        dates = f"{depart:%d %b %Y}" + (f" – {end:%d %b %Y}" if end else "")
        label = f"{place(cfg, dest)} · {TRIP_NAMES[trip]} · {dates}"
        yield label, flights_url(build_query(cfg, dest, depart, end))


def _failed_quotes(cfg: dict, today: date) -> list[str]:
    """Historical prices only, never linked as available fares or included in rankings."""
    rows = []
    for o in sorted(cfg.get("_unverified") or [], key=lambda x: x.checked_at, reverse=True):
        when, _ = long_dates(o, today)
        rows.append(f"{place(cfg, o.dest)} · {TRIP_NAMES[o.trip]} · {when} · "
                    f"last seen at {money(cfg, o.price)} on {_sgt_stamp(o.checked_at)}")
    return rows


def long_dates(o: Obs, today: date) -> tuple[str, str]:
    """('Sat 9 Jan – Sat 16 Jan 2027', '7 nights') for returns, ('Sat 9 Jan 2027', '') for one-ways."""
    if not o.ret:
        return fmt_date(o.depart, today), ""
    dep = f"{o.depart:%a} {o.depart.day} {o.depart:%b}"
    if o.depart.year != o.ret.year:
        dep += f" {o.depart.year}"
    nights = (o.ret - o.depart).days
    return f"{dep} – {fmt_date(o.ret, today)}", f"{nights} night{'s' if nights != 1 else ''}"


def vs_typical(o: Obs, base: dict) -> int | None:
    typical = base.get((o.dest, o.trip))
    if not typical:
        return None
    pct = round((1 - o.price / typical) * 100)
    return pct if pct >= 5 else None


def dashboard_data(cfg: dict, history: list[Obs], now: datetime, today: date) -> dict:
    """Top fares per region and trip type, from fares seen in the last `lookback_days` days."""
    d = cfg.get("dashboard", {})
    top_n, days = int(d.get("top_n", 3)), int(d.get("lookback_days", 7))
    cutoff = now - timedelta(days=days)
    latest: dict[str, Obs] = {}
    for o in history:
        if o.checked_at >= cutoff and o.depart > today:
            if o.key not in latest or o.checked_at > latest[o.key].checked_at:
                latest[o.key] = o  # a later re-check of the same dates replaces the older price
    regions = []
    for rk, region in cfg["regions"].items():
        airports = set(region["airports"])
        groups = []
        for trip in region_trips(region):
            fares = sorted(
                (o for o in latest.values() if o.region == rk and o.trip == trip and o.dest in airports),
                key=lambda o: (o.price, o.depart),
            )
            by_city: dict[str, Obs] = {}
            for o in fares:
                by_city.setdefault(o.dest, o)
            groups.append({"trip": trip, "top": fares[:top_n], "by_city": list(by_city.values())})
        regions.append({"key": rk, "label": region.get("label", rk), "group": region.get("group_label", ""), "groups": groups})
    return {"regions": regions, "lookback_days": days}


def _index_groups(data: dict) -> list[tuple[str, list[tuple]]]:
    """[(group label, entries)], where each entry is (region, trip group shown, cheapest fare or None),
    cheapest first within each group. Groups keep their config order."""
    grouped: dict[str, list[tuple]] = {}
    for r in data["regions"]:
        priced = [g for g in r["groups"] if g["top"]]
        g = next((g for g in priced if g["trip"] == "rt"), (priced or r["groups"])[0])
        grouped.setdefault(r["group"], []).append((r, g, g["top"][0] if g["top"] else None))
    for entries in grouped.values():
        entries.sort(key=lambda x: x[2].price if x[2] else float("inf"))
    return list(grouped.items())


def render_html(cfg: dict, data: dict, now: datetime, today: date, base: dict) -> str:
    s = cfg["search"]
    origin, days = esc(s["origin"]), data["lookback_days"]
    names = {**AIRPORT_NAMES, **cfg.get("names", {})}
    status, coverage, times, problems = _scan_summary(cfg)
    issue_line = f'<p class="muted">{esc(problems)}</p>' if problems else ""
    manual = "".join(f'<li><a href="{esc(u)}" target="_blank" rel="noopener">{esc(label)}</a></li>'
                     for label, u in manual_checks(cfg, today))
    if manual:
        issue_line += (f'<details class="pending"><summary>Check failed searches on Google Flights</summary>'
                       f'<p class="note">Up to six searches from this scan. Prices are unconfirmed.</p>'
                       f'<ul>{manual}</ul></details>')
    failed = _failed_quotes(cfg, today)
    pending = ""
    if failed:
        rows = "".join(f"<li>{esc(row)}</li>" for row in failed)
        pending = (
            f'<details class="pending"><summary>Failed rechecks · {len(failed)} unverified prices</summary>'
            f'<p class="note">These older quotes are excluded from rankings.</p><ul>{rows}</ul></details>'
        )

    def url(o: Obs) -> str:
        return esc(flights_url(build_query(cfg, o.dest, o.depart, o.ret)))

    index_groups = _index_groups(data)
    nav = []
    for group_label, entries in index_groups:
        chips = []
        missing = []
        for r, g, best in entries:
            if not best:
                missing.append(esc(r["label"]))
                continue
            inner = (
                f'<span class="chip-price">{esc(money(cfg, best.price))}</span>'
                f'<span class="chip-kind">{TRIP_NAMES[g["trip"]].lower()}, {esc(names.get(best.dest, best.dest))}</span>'
            )
            chips.append(f'<li><a href="#{esc(r["key"])}"><span class="chip-name">{esc(r["label"])}</span>{inner}</a></li>')
        if group_label and len(index_groups) > 1:
            nav.append(f'<p class="group-title">{esc(group_label)}</p>')
        if chips:
            nav.append(f'<ul class="index">{"".join(chips)}</ul>')
        if missing:
            nav.append(f'<details><summary>Regions without an eligible quote ({len(missing)})</summary>'
                       f'<p class="note">{", ".join(missing)}</p></details>')

    sections = []
    for r in data["regions"]:
        if not any(g["top"] for g in r["groups"]):
            continue
        parts = [f'<section id="{esc(r["key"])}"><h2>{esc(r["label"])}</h2>']
        multi = len(r["groups"]) > 1
        for g in r["groups"]:
            kind = TRIP_NAMES[g["trip"]]
            if multi:
                parts.append(f"<h3>{kind}</h3>")
            if not g["top"]:
                parts.append(f'<p class="empty">No eligible {kind.lower()} quote in the last {days} days.</p>')
                continue
            rows = []
            for o in g["top"]:
                when, nights = long_dates(o, today)
                pct = vs_typical(o, base)
                rows.append(
                    f'<li><a class="fare" href="{url(o)}" target="_blank" rel="noopener">'
                    f'<span class="code">{esc(o.dest)}</span>'
                    f'<span class="info"><span class="city">{esc(names.get(o.dest, o.dest))}</span>'
                    f'<span class="when">{esc(when)}'
                    + (f'<span class="nights">{nights}</span>' if nights else "")
                    + f'</span><span class="how">{esc(_flight_details(o))}</span></span>'
                    f'<span class="cost"><span class="price">{esc(money(cfg, o.price))}</span>'
                    + (f'<span class="deal">{pct}% below typical</span>' if pct else "")
                    + f'<span class="age">Seen {ago(now, o.checked_at)}</span></span></a></li>'
                )
            parts.append(f'<ol class="fares">{"".join(rows)}</ol>')
            if len(g["by_city"]) > 1:
                trs = "".join(
                    f'<tr><td>{esc(names.get(o.dest, o.dest))} <span class="muted">{esc(o.dest)}</span></td>'
                    f"<td>{esc(long_dates(o, today)[0])}</td>"
                    f'<td>{_sgt_stamp(o.checked_at)}</td>'
                    f'<td class="num"><a href="{url(o)}" target="_blank" rel="noopener">{esc(money(cfg, o.price))}</a></td></tr>'
                    for o in g["by_city"]
                )
                parts.append(
                    f'<details><summary>Cheapest in each city ({len(g["by_city"])})</summary>'
                    '<div class="table-wrap"><table><thead><tr><th scope="col">City</th>'
                    '<th scope="col">Dates</th><th scope="col">Seen</th><th scope="col" class="num">Price</th></tr></thead>'
                    f"<tbody>{trs}</tbody></table></div></details>"
                )
        parts.append("</section>")
        sections.append("".join(parts))

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Cheap fares from {origin}</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><text y='.9em' font-size='90'>✈️</text></svg>">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Barlow:wght@400;500;600&family=Barlow+Condensed:wght@600;700&display=swap" rel="stylesheet">
<style>{DASHBOARD_CSS}</style>
</head>
<body>
<header class="top">
<h1>Departing {origin}</h1>
<p class="updated">Dashboard built {_sgt_stamp(now)}</p>
<div class="scan" data-status="{esc(status)}" role="status">
<strong>Scan health · {esc(status)}</strong>
<p>{esc(coverage)}</p>{issue_line}
<p class="muted">{esc(times)}</p>
</div>
{pending}
</header>
<nav aria-label="Regions, cheapest first">
<p class="nav-title">Lowest fares observed in the last {days} days</p>
<p class="note">Return prices cover both directions. Airlines and stops describe only the outbound flight.
Check the return leg and current price on Google Flights.</p>
{"".join(nav)}
</nav>
<main>{"".join(sections)}</main>
<footer><p>Google Flights · {s.get("adults", 1)} adult · {esc(s.get("cabin", "economy"))}.
“Below typical” compares a fare with the median for that airport and trip type across different travel dates.</p></footer>
</body>
</html>
"""


def render_md(cfg: dict, data: dict, now: datetime, today: date, base: dict) -> str:
    s = cfg["search"]
    names = {**AIRPORT_NAMES, **cfg.get("names", {})}
    status, coverage, times, problems = _scan_summary(cfg)

    def cell(text) -> str:
        return str(text).replace("|", "\\|")

    def url(o: Obs) -> str:
        return flights_url(build_query(cfg, o.dest, o.depart, o.ret))

    out = [
        f"# Cheap fares from {s['origin']}",
        "",
        f"Dashboard built {_sgt_stamp(now)}",
        "",
        f"> **Scan health · {status}**<br>",
        f"> {coverage}<br>",
        *([f"> {problems}<br>"] if problems else []),
        f"> {times}",
        "",
        f"Fares for {s.get('adults', 1)} adult in {s.get('cabin', 'economy')}, seen in the last "
        f"{data['lookback_days']} days. Return prices cover both directions. Airlines and stops describe only "
        "the outbound flight. Check the return leg and current price on Google Flights.",
        "",
    ]
    manual = list(manual_checks(cfg, today))
    if manual:
        out += ["<details><summary>Check failed searches on Google Flights</summary>", "",
                "Up to six searches from this scan. Prices are unconfirmed.", ""]
        out += [f"- [{cell(label)}]({href})" for label, href in manual]
        out += ["", "</details>", ""]
    failed = _failed_quotes(cfg, today)
    if failed:
        out += [f"<details><summary>Failed rechecks · {len(failed)} unverified prices</summary>", "",
                "These older quotes are excluded from rankings.", ""]
        out += [f"- {esc(row)}" for row in failed]
        out += ["", "</details>", ""]
    for group_label, entries in _index_groups(data):
        out += [f"**{group_label or 'Cheapest by destination'}**", ""]
        missing = []
        for r, g, best in entries:
            if best:
                out.append(f"- [{r['label']}](#{r['label'].lower().replace(' ', '-')}) "
                           f"{money(cfg, best.price)} {TRIP_NAMES[g['trip']].lower()}")
            else:
                missing.append(r["label"])
        out.append("")
        if missing:
            out += [f"<details><summary>Regions without an eligible quote ({len(missing)})</summary>", "",
                    ", ".join(missing), "", "</details>", ""]
    for r in data["regions"]:
        if not any(g["top"] for g in r["groups"]):
            continue
        out += [f"## {r['label']}", ""]
        multi = len(r["groups"]) > 1
        for g in r["groups"]:
            if multi:
                out += [f"### {TRIP_NAMES[g['trip']]}", ""]
            if not g["top"]:
                out += [f"_No eligible quote in the last {data['lookback_days']} days._", ""]
                continue
            for o in g["top"]:
                when, nights = long_dates(o, today)
                pct = vs_typical(o, base)
                discount = f" · {pct}% below route median" if pct else ""
                out += [
                    f"- [**{money(cfg, o.price)}**]({url(o)}) · {cell(place(cfg, o.dest))}{discount}<br>",
                    f"  {cell(when)}{f' ({nights})' if nights else ''}<br>",
                    f"  {esc(_flight_details(o))} · Seen {ago(now, o.checked_at)}",
                ]
            out.append("")
            if len(g["by_city"]) > 1:
                out += ["<details><summary>Cheapest in each city</summary>", "", "| City | Dates | Seen | Price |", "|---|---|---|---|"]
                out += [
                    f"| {cell(names.get(o.dest, o.dest))} ({o.dest}) | {cell(long_dates(o, today)[0])} | "
                    f"{_sgt_stamp(o.checked_at)} | [{money(cfg, o.price)}]({url(o)}) |"
                    for o in g["by_city"]
                ]
                out += ["", "</details>", ""]
    return "\n".join(out) + "\n"


def write_dashboards(cfg: dict, history: list[Obs], now: datetime, today: date, base: dict) -> None:
    data = dashboard_data(cfg, history, now, today)
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    (DOCS_DIR / ".nojekyll").write_text("", encoding="utf-8")  # serve the page as-is on GitHub Pages
    (DOCS_DIR / "classic.html").write_text(render_html(cfg, data, now, today, base), encoding="utf-8")
    DASHBOARD_HTML.write_text(site_data.build(ROOT, cfg, cfg.get("_archive", history),
                                             history, now, today, AIRPORT_NAMES), encoding="utf-8")
    DASHBOARD_MD.write_text(render_md(cfg, data, now, today, base), encoding="utf-8")


# ------------------------------------------------------------------------ telegram


def telegram_api(method: str, payload: dict | None = None) -> dict:
    token = get_secret("TELEGRAM_BOT_TOKEN")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30, context=SSL_CTX) as r:
            response = json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Telegram {method} failed (HTTP {e.code}).") from None
    # A successful HTTP exchange alone must not advance alert or digest state.
    if not isinstance(response, dict) or response.get("ok") is not True:
        raise RuntimeError(f"Telegram did not acknowledge {method}.")
    return response


def visible_len(text: str) -> int:
    """Length as Telegram counts it: without HTML tags (so link addresses don't count)."""
    return len(html.unescape(re.sub(r"<[^>]+>", "", text)))


def split_message(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    chunks, cur = [], ""
    for block in text.split("\n\n"):
        candidate = f"{cur}\n\n{block}" if cur else block
        if visible_len(candidate) <= limit:
            cur = candidate
            continue
        if cur:
            chunks.append(cur)
        while visible_len(block) > limit:  # a single oversized block: split on line breaks
            cut = block.rfind("\n", 0, limit)
            cut = cut if cut > 0 else limit
            chunks.append(block[:cut])
            block = block[cut:].lstrip("\n")
        cur = block
    if cur:
        chunks.append(cur)
    return chunks


def send_message(text: str, dry_run: bool = False) -> bool:
    """Send to Telegram. Returns True if sent; prints instead when dry-running or not configured."""
    chat = get_secret("TELEGRAM_CHAT_ID")
    if dry_run or not get_secret("TELEGRAM_BOT_TOKEN") or not chat:
        log("\n" + "=" * 18 + " Telegram message (not sent) " + "=" * 18 + "\n" + text + "\n")
        return False
    for chunk in split_message(text):
        telegram_api(
            "sendMessage",
            {"chat_id": chat, "text": chunk, "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}},
        )
    log("Telegram API accepted all message chunks.")
    return True


def recent_chats() -> dict:
    chats = {}
    for u in telegram_api("getUpdates").get("result", []):
        msg = u.get("message") or u.get("channel_post") or {}
        c = msg.get("chat")
        if c:
            chats[c["id"]] = c.get("username") or c.get("title") or c.get("first_name") or ""
    return chats


def setup_telegram() -> int:
    print("Telegram setup\n")
    print("1. In Telegram, open a chat with @BotFather, send /newbot and follow the prompts.")
    token = input("2. Paste the token BotFather gives you, then press Enter: ").strip()
    if not token:
        print("No token entered. Run this again when you have it.")
        return 1
    os.environ["TELEGRAM_BOT_TOKEN"] = token
    try:
        bot = telegram_api("getMe")["result"]["username"]
    except Exception as e:
        print(f"That token didn't work: {e}")
        return 1
    print(f"   Found your bot: @{bot}")
    input(f"3. In Telegram, open a chat with @{bot}, send it any message (e.g. hi), then press Enter here...")
    chats = {}
    for _ in range(3):
        chats = recent_chats()
        if chats:
            break
        time.sleep(3)
    if not chats:
        print("   I couldn't see your message yet. Send the bot a message and run this setup again.")
        return 1
    chat_id = list(chats)[-1]
    SECRETS_PATH.write_text(
        "# Telegram credentials for the flight tracker. Keep this file private.\n"
        f'telegram_bot_token = "{token}"\n'
        f'telegram_chat_id = "{chat_id}"\n',
        encoding="utf-8",
    )
    os.environ["TELEGRAM_CHAT_ID"] = str(chat_id)
    send_message("✅ Flight tracker connected. Deal alerts and a daily summary will arrive here.")
    print(f"   Saved to {SECRETS_PATH.name} and sent you a test message. Done.")
    return 0


# ---------------------------------------------------------------------------- main


def hours_since(iso: str | None, now: datetime) -> float:
    return (now - datetime.fromisoformat(iso)).total_seconds() / 3600 if iso else float("inf")


def show_status() -> int:
    cfg = load_config()
    state = load_state()
    now = datetime.now(timezone.utc)
    gap = float(cfg.get("schedule", {}).get("min_hours_between_runs", 7))
    last = state.get("last_run")
    print(f"Last search run:  {state.get('last_run_summary', 'never')}")
    if last:
        due = datetime.fromisoformat(last) + timedelta(hours=gap)
        when = "at the next scheduled run" if due <= now else f"after {due.astimezone(SGT):%a %d %b %H:%M} SGT"
        print(f"Next search:      {when}")
    print(f"Last healthy scan: {_sgt_stamp(state.get('health', {}).get('last_success'))}")
    print(f"Next scan limit: {scan_cap(cfg.get('schedule', {}), state.get('volume', {}))}")
    print(f"Last daily summary: {state.get('last_digest', 'never')}")
    print(f"Fares in history: {len(load_history())}")
    print(f"Telegram set up:  {'yes' if get_secret('TELEGRAM_BOT_TOKEN') and get_secret('TELEGRAM_CHAT_ID') else 'no'}")
    print(f"Log file:         {LOG_PATH}")
    return 0


def run(args, now: datetime | None = None) -> int:
    if not acquire_lock():
        print("Another copy of the tracker is running; skipping this check.")
        return 0
    try:
        return _run(args, now)
    finally:
        release_lock()


def initial_health(state, history):
    """Do not infer successful collection from the old last_run field."""
    health = dict(state.get("health", {}))
    health.setdefault("last_attempt", state.get("last_run"))
    health.setdefault("last_success", None)
    if history:
        health["last_fare"] = max(o.checked_at for o in history).isoformat()
    health.setdefault("status", "Unknown")
    return health


def health_notice(health):
    issues = ", ".join(f"{k.replace('_', ' ')} × {n}" for k, n in health["issues"].items())
    if any(k in health["issues"] for k in ("verification", "rate_limit", "blocked")):
        action = "Google restricted access. Google searches paused until the next scan."
    elif health["stopped"]:
        action = "The scan ended early. The next scan will start at reduced volume."
    elif health["status"] == "Unhealthy":
        action = "The daily digest is paused. Check the source and recent logs."
    else:
        action = "Some searches were unavailable. Check the fare timestamps."
    backup = health.get("backup")
    note = ""
    if backup:
        note = (f"WhentoFly · {backup['requests']} requests · {backup['fresh']} fresh offers · "
                f"{backup['cached']} withheld · {backup['errors']} errors"
                + (" · limited" if backup["limited"] else ""))
    return "\n".join(filter(None, [
        "⚠️ <b>Flight tracker</b>", esc(scan_summary(health)), esc(issues), action, note,
    ]))


def follow_up(plan, candidates, today, now, horizon):
    """Rotate exact-date rechecks at different lags independently of price."""
    if len(plan) < 6:
        return plan
    lag = (7, 14, 30)[now.hour // 8]
    pool = [o for o in candidates if (now - o.checked_at).days == lag
            and (o.ret or o.depart) <= today + timedelta(days=horizon)]
    if pool:
        o = random.choice(pool)
        item = (o.region, o.dest, o.trip, o.depart, o.ret)
        if item not in plan:
            plan = [plan[0], item, *plan[1:-1]]
    return plan


def open_watches():
    watch_key.configure(ROOT)
    return private_trips.load(ROOT)


def _run(args, now: datetime | None) -> int:
    cfg = load_config()
    a, schedule = cfg["alerts"], cfg.get("schedule", {})
    now = now or datetime.now(timezone.utc).replace(microsecond=0)
    local = now.astimezone(SGT)
    today = local.date()
    this_week = week_key("", "", today).split("|")[2]

    state = load_state()
    alerted = {k: v for k, v in state.get("alerted", {}).items() if date.fromisoformat(k.split("|")[2]) >= today}
    state["alerted"] = alerted
    state["checked"] = {k: v for k, v in state.get("checked", {}).items() if k.split("|")[2] >= this_week}
    gap = float(schedule.get("min_hours_between_runs", 7))
    search_due = args.force or args.dry_run or hours_since(state.get("last_run"), now) >= gap
    digest_due = args.force_digest or (
        state.get("last_digest") != today.isoformat() and local.hour >= int(a.get("digest_hour_sgt", 8))
    )
    if not search_due and not digest_due:
        print(f"Nothing due yet (last search {hours_since(state.get('last_run'), now):.1f}h ago).")
        return 0

    raw = [o for o in load_history() if o.checked_at >= research.cutoff(now)]
    history, dropped = prepare_history(cfg, raw, state)
    checks = read_checks(CHECKS_PATH)
    visible = visible_history(cfg, raw, checks, now, today)
    health = cfg["_health"] = initial_health(state, history)
    if dropped:
        log(f"Excluded {dropped} observations from rankings and medians. Raw history retained.")
    base = baselines(history, now, int(a.get("baseline_days", 30)), int(a.get("min_samples", 15)))
    telegram_ok = True

    def notify(text: str) -> bool:
        nonlocal telegram_ok
        try:
            return send_message(text, args.dry_run)
        except Exception as e:
            telegram_ok = False
            log(f"Could not send Telegram message ({type(e).__name__}).")
            return False

    failed = watch_error = backup_error = False
    if search_due:
        if not args.dry_run:
            trim_log()
        volume = state.setdefault("volume", {})
        limit = args.limit or scan_cap(schedule, volume)
        # Explicit no-matches are retired. A failed recheck still deserves
        # another chance on a later run, but is never ranked or sent as a deal.
        candidates = visible + cfg["_unverified"]
        planner = {**cfg, "search": cfg["search"].copy()}
        if limit < schedule.get("scan_sizes", [179])[-1]:
            planner["search"]["days_ahead_max"] = min(
                cfg["search"]["days_ahead_max"], schedule.get("recovery_horizon_days", 330))
        plan = plan_searches(planner, candidates, state["checked"], now, today, random.Random())
        plan = choose_batch(plan, candidates, checks, limit)
        plan = follow_up(plan, candidates, today, now, planner["search"]["days_ahead_max"])
        watches, priority = None, []
        if not args.dry_run:
            try:
                watches = open_watches()
                # Keep every search inside the same rate, retry, and stop limits.
                priority = private_trips.plan(watches, today, min(12, len(plan) // 3),
                                              schedule.get("watch_horizon_days", 355))
            except Exception:
                watches = None
                watch_error = True
                log("Private schedule unavailable. Check the watch configuration.")
        if priority:
            plan = priority + plan[:-len(priority)]
        cfg.update(_when=now, _research=[], _watches=watches, _watch_records=[])
        log(f"\n=== {local:%Y-%m-%d %H:%M} SGT · {len(plan)} searches planned · {len(raw)} fares in history ===")
        sleep = (lambda _s: None) if args.no_delay else time.sleep
        found, batch, stopped = run_searches(cfg, plan, now, sleep=sleep)
        health = state["health"] = cfg["_health"] = summarize(batch, stopped, now, health)
        # Only aggregate health counts include private searches. Keep route keys,
        # research, watch prices and alerts out of all other public channels.
        watch_batch, batch = batch[:len(priority)], batch[len(priority):]
        health["failed_dates"] = [c.key for c in batch if c.status == "error"][:6]
        watch_found = [o for o in found if o.region == "_private"]
        found = [o for o in found if o.region != "_private"]
        state["last_run"] = now.isoformat()
        state["last_run_summary"] = f"{local:%a %d %b %H:%M} SGT · {scan_summary(health)}"
        if not args.limit:
            adjust_volume(schedule, volume, health)
        log("Done: " + scan_summary(health))
        if health["issues"]:
            log(f"Final errors: {health['issues']}")
        for c in batch:
            if c.status in ANSWERED:
                state["checked"][week_key(c.dest, c.trip, date.fromisoformat(c.depart))] = c.checked_at
        checks.extend(batch)
        raw.extend(found)
        history.extend(found)
        visible = visible_history(cfg, raw, checks, now, today)
        failed = bool(stopped) or health["status"] == "Unhealthy"
        if not args.dry_run:
            keep = max(14, int(cfg.get("dashboard", {}).get("lookback_days", 7)),
                       1 + int(a.get("digest_lookback_hours", 72)) // 24)
            save_checks(CHECKS_PATH, checks, now, keep)
            save_history(raw, now)
            save_state(state)
            if watches:
                try:
                    enabled = get_secret("TELEGRAM_BOT_TOKEN") and get_secret("TELEGRAM_CHAT_ID")
                    private_trips.finish(watches, ROOT, watch_found, watch_batch, now,
                                         notify if enabled else None, cfg["_watch_records"])
                except Exception:
                    watch_error = True
                    log("Encrypted watch update failed. Previous snapshot preserved.")
            if backup_scan.due(cfg, args, health):
                enabled = get_secret("TELEGRAM_BOT_TOKEN") and get_secret("TELEGRAM_CHAT_ID")
                backup_error = not backup_scan.run(
                    cfg, ROOT, plan[len(priority):], batch, state,
                    notify if enabled else None, save_state, sleep, log)
            research.archive(ROOT, cfg["_research"], now)
            cfg["_archive"] = history
            write_dashboards(cfg, visible, now, today, base)

        if health["status"] != "Healthy" and state.get("last_warning") != today.isoformat():
            if notify(health_notice(health)):
                state["last_warning"] = today.isoformat()
        # Do not lose a new target hit merely because another query failed.
        # On an interrupted/unhealthy scan disable all relative-price triggers.
        deals = find_deals(cfg, found, {} if failed else base, alerted)
        if health.get("backup"):
            remaining = int(a.get("max_alerts_per_run", 8)) - health["backup"]["sent"]
            deals = deals[:max(0, remaining)]
        coverage = f"<i>Partial scan · {health['completed']}/{health['planned']} answered</i>\n\n" if failed else ""
        if deals and notify(coverage + format_deals(cfg, deals, today)):
            for d in deals:
                alerted[d.obs.key] = d.obs.price

    digest_fresh = hours_since(health.get("last_attempt"), now) < 24
    if (digest_due and visible and digest_fresh and health["status"] in {"Healthy", "Degraded"}
            and not health.get("stopped")):
        if not search_due:
            print("Digest only. No fare search due.")
        run_info = f"Last search: {state.get('last_run_summary', 'none yet')}"
        if notify(format_digest(cfg, visible, now, today, base, run_info)):
            state["last_digest"] = today.isoformat()
            if local.weekday() == 6 and a.get("weekly_top"):
                picks = site_data.weekly(ROOT, cfg, history, visible, now, today)
                if picks:
                    lines = ["<b>Weekly picks · Singapore</b>", "Ranked by value and leave, assuming next-day arrival."]
                    for o, score, percentile, leave in picks:
                        lines.append(f"{link(cfg, o, o.dest)} · {fmt_dates(o, today)} · {money(cfg, o.price)}"
                                     f" · {leave} leave days · {score}/100 · percentile {percentile}")
                    notify("\n".join(lines))
    elif not search_due:
        # A delayed schedule can land inside the minimum gap after a failed
        # scan. An outstanding but ineligible digest is still a no-op.
        print(f"Nothing due yet (last search {hours_since(state.get('last_run'), now):.1f}h ago, digest paused).")
        return 0

    if args.dry_run:
        log("Dry run: no prices, state or dashboards saved.")
    else:
        save_state(state)
    return 1 if (failed or watch_error or backup_error or not telegram_ok) else 0


def main() -> int:
    p = argparse.ArgumentParser(description="Cheap flight tracker from Singapore (Google Flights + Telegram).")
    p.add_argument("--force", action="store_true", help="search now, ignoring the schedule")
    p.add_argument("--status", action="store_true", help="show when it last ran and exit")
    p.add_argument("--setup-telegram", action="store_true", help="connect your Telegram bot and exit")
    p.add_argument("--test-telegram", action="store_true", help="send a test message and exit")
    p.add_argument("--dry-run", action="store_true", help="print messages instead of sending; save nothing")
    p.add_argument("--limit", type=int, default=0, help="only run the first N searches (for testing)")
    p.add_argument("--no-delay", action="store_true", help="skip the pause between searches")
    p.add_argument("--force-digest", action="store_true", help="send the daily summary now")
    p.add_argument("--dashboard", action="store_true", help="rebuild the dashboard from saved data and exit")
    p.add_argument("--initialize-watches", action="store_true", help="validate and publish the encrypted schedule only")
    args = p.parse_args()
    if args.limit < 0:
        p.error("--limit must be non-negative")

    if args.initialize_watches:
        try:
            watches = open_watches()
            if watches:
                now = datetime.now(timezone.utc).replace(microsecond=0)
                private_trips.plan(watches, now.astimezone(SGT).date(), 1, 355)
                private_trips.finish(watches, ROOT, [], [], now, None, [])
                print("Private watch settings validated and encrypted.")
            else:
                print("Public watch key ready for enrolment.")
            return 0
        except Exception:
            print("Watch setup failed. Check the main branch configuration.")
            return 1
    if args.setup_telegram:
        return setup_telegram()
    if args.status:
        return show_status()
    if args.dashboard:
        cfg = load_config()
        now = datetime.now(timezone.utc).replace(microsecond=0)
        raw = [o for o in load_history() if o.checked_at >= research.cutoff(now)]
        state = load_state()
        history, _ = prepare_history(cfg, raw, state)
        cfg["_archive"] = history
        cfg["_health"] = initial_health(state, history)
        today = now.astimezone(SGT).date()
        visible = visible_history(cfg, raw, read_checks(CHECKS_PATH), now, today)
        a = cfg["alerts"]
        base = baselines(history, now, int(a.get("baseline_days", 30)), int(a.get("min_samples", 15)))
        write_dashboards(cfg, visible, now, today, base)
        print(f"Dashboard written to {DASHBOARD_HTML.relative_to(ROOT)} and {DASHBOARD_MD.name}")
        return 0
    if args.test_telegram:
        ok = send_message("✅ Flight tracker test message.")
        print("Sent." if ok else "Not sent: run  python tracker.py --setup-telegram  first.")
        return 0 if ok else 1
    try:
        return run(args)
    except Exception:
        log("Crashed:\n" + traceback.format_exc())  # scheduled runs have no console, so keep it in the log
        return 1


if __name__ == "__main__":
    sys.exit(main())
