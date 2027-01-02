"""Failover for due scheduled scans only. Keep Google recovery metrics intact."""

import base64
from datetime import date, datetime, timedelta, timezone
import json
import os
import re
from urllib.error import HTTPError

from nacl.public import SealedBox

import watch_key
import whentofly


SOURCE_ERRORS = {"verification", "blocked", "rate_limit", "http", "network",
                 "timeout", "incomplete", "parse"}
SLOTS = 8  # reserve the provider's maximum live lookups even on errors or cache hits


def due(cfg, args, health):
    return (cfg.get("backup", {}).get("whentofly") is True
            and cfg["search"]["currency"] == "SGD" and cfg["search"]["cabin"] == "economy"
            and not (args.force or args.force_digest or args.limit or args.dry_run or args.no_delay)
            and os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("GITHUB_EVENT_NAME") == "schedule"
            and os.getenv("GITHUB_REPOSITORY") == "nchh18/flight-tracker"
            and os.getenv("GITHUB_REF") == "refs/heads/main" and os.getenv("GITHUB_RUN_ATTEMPT") == "1"
            and bool(SOURCE_ERRORS.intersection(health["issues"]))
            and health.get("stopped") != "time_budget")


def _public(cfg, plan, batch):
    settings = cfg["search"]
    for (region, dest, trip, dep, ret), check in zip(plan, batch, strict=True):
        if region == "_private" or check.status not in ("error", "skipped"):
            continue
        if check.status == "error" and check.issue not in SOURCE_ERRORS:
            continue
        target = cfg["regions"][region].get("round_trip_target" if trip == "rt" else "one_way_target")
        if target and target > 0:
            yield whentofly.Search(settings["origin"], dest, dep, dep, ret, settings["adults"], target)


def _open(key, encoded):
    return json.loads(SealedBox(key).decrypt(base64.b64decode(encoded, validate=True)))


def _priority(cfg, root, key, ledger, today):
    # Only this opt-in file is for the external provider. Never read TRACKER_TRIPS.
    path = root / "data" / "backup.sealed"
    if not path.exists():
        return
    watch = _open(key, path.read_bytes().strip())
    airports, cursor = watch["airports"], ledger.get("cursor", 0)
    dest = airports[cursor % len(airports)]
    first = max(today + timedelta(days=1), date.fromisoformat(watch["start"]))
    last = date.fromisoformat(watch["end"])
    low, high = watch["min"], watch["max"]
    horizon = today + timedelta(days=cfg["schedule"]["watch_horizon_days"])
    latest = min(last + timedelta(days=high + 2), horizon)
    if not (re.fullmatch("[A-Z]{3}", dest) and 1 <= low <= high <= 30
            and 1 <= watch["party"] <= 9 and watch["budget"] > 0):
        raise ValueError("Invalid backup watch")
    if first <= last and first + timedelta(days=low) <= latest:
        return whentofly.Search(cfg["search"]["origin"], dest, first, last, latest,
                                watch["party"], watch["budget"], (low, high))


def _alert(quote, cfg, key, state, today, notify, stats):
    # Save only the encrypted next alert thresholds, never links or API responses.
    ledger = state["backup"]
    recent = _open(key, ledger["thresholds"]) if ledger.get("thresholds") else {}
    recent = {k: v for k, v in recent.items() if k.split("|")[2] >= today.isoformat()}
    s = quote.search
    identity = f"{s.origin}|{s.dest}|{quote.depart}|{quote.back}|{s.adults}"
    drop = 1 - cfg["alerts"]["realert_drop_pct"] / 100
    if not s.nights:
        public_key = f"{s.dest}|{'rt' if quote.back else 'ow'}|{quote.depart}|{quote.back or ''}"
        previous = state.get("alerted", {}).get(public_key)
        if previous and quote.price > previous * drop:
            return
    if identity in recent and quote.price > recent[identity]:
        return
    recent[identity] = quote.price * drop
    encrypted = SealedBox(key.public_key).encrypt(json.dumps(recent).encode())
    if notify(quote.message()):
        ledger["thresholds"] = base64.b64encode(encrypted).decode()
        stats["sent"] += 1
    else:
        stats["errors"] += 1


def run(cfg, root, plan, batch, state, notify, save, sleep, log):
    stats = state["health"]["backup"] = dict.fromkeys(
        ("requests", "fresh", "cached", "filtered", "errors", "sent", "limited"), 0)
    ledger = state.setdefault("backup", {})
    try:
        if not notify:
            raise ValueError("No alert destination")
        key = watch_key._key()
        today = datetime.now(whentofly.SGT).date()
        searches = []
        try:
            priority = _priority(cfg, root, key, ledger, today)
            if priority:
                searches.append(priority)
        except Exception:
            stats["errors"] += 1
            log("WhentoFly watch unavailable. Check the encrypted settings.")
        for search in _public(cfg, plan, batch):
            searches.append(search)
            if len(searches) == 2:
                break
        budget = min(60, cfg["backup"]["daily_live_budget"])
        for search in searches:
            if stats["requests"]:
                sleep(2)
            day = datetime.now(timezone.utc).date().isoformat()
            if ledger.get("day") != day:
                ledger.update(day=day, reserved=0)
            if ledger["reserved"] + SLOTS > budget:
                stats["limited"] = 1
                break
            ledger["reserved"] += SLOTS
            if search.nights:
                ledger["cursor"] = ledger.get("cursor", 0) + 1
            stats["requests"] += 1
            save(state)
            quote = whentofly.lookup(cfg, search, stats)
            if quote and stats["sent"] < cfg["alerts"]["max_alerts_per_run"]:
                _alert(quote, cfg, key, state, today, notify, stats)
                save(state)
            if stats["limited"]:
                break
    except HTTPError as exc:
        stats["limited"] = int(exc.code == 429)
        stats["errors"] += 1
        log(f"WhentoFly stopped (HTTP {exc.code}).")
    except Exception as exc:
        # Do not expose request URLs, response bodies, watch data or credentials.
        stats["errors"] += 1
        log(f"WhentoFly unavailable ({type(exc).__name__}).")
    log(f"WhentoFly backup · {stats}")
    save(state)
    return stats["errors"] == 0
