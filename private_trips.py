"""Scheduled watches. The only persisted output is authenticated ciphertext."""

import base64
from dataclasses import asdict
from datetime import date, datetime, timedelta
from html import escape
import json
import os
from pathlib import Path
import re

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import research


def _file(root):
    return Path(root) / "docs" / "watches.bin"


def _validate(trip):
    codes = trip["airports"]
    if not isinstance(codes, list) or not 1 <= len(codes) <= 100:
        raise ValueError
    if any(not re.fullmatch("[A-Z]{3}", c) or c == "SIN" for c in codes):
        raise ValueError
    if date.fromisoformat(trip["start"]) > date.fromisoformat(trip["end"]):
        raise ValueError
    if trip.get("returnBy"):
        date.fromisoformat(trip["returnBy"])
    if not 1 <= int(trip.get("party", 1)) <= 9 or not -1 <= int(trip.get("maxStops", -1)) <= 127:
        raise ValueError
    if not 0 <= int(trip.get("bags", 0)) <= 127 or int(trip.get("budget") or 0) < 0:
        raise ValueError
    if not 1 <= int(trip["min"]) <= int(trip["max"]) <= 365:
        raise ValueError
    if any(not isinstance(trip.get(field) or "", str) for field in ("name", "airline")):
        raise ValueError


def _same_search(left, right):
    # Renaming a watch or adjusting its target should not erase two years of prices.
    fields = ("start", "end", "returnBy", "min", "max", "party", "bags",
              "maxStops", "openJaw", "airline")
    return (set(left["airports"]) == set(right["airports"])
            and all(left.get(field) == right.get(field) for field in fields))


def load(root):
    raw = os.environ.get("TRACKER_TRIPS")
    if not raw:
        return None
    try:
        config = json.loads(raw)
        encoded = config["key"]
        if not re.fullmatch("[A-Za-z0-9_-]{43}", encoded):
            raise ValueError
        cipher = AESGCM(base64.urlsafe_b64decode(encoded + "="))
        trips, prefs = config["trips"], config.get("prefs", {})
        if not isinstance(trips, list) or not isinstance(prefs, dict):
            raise ValueError
        for trip in trips:
            _validate(trip)
        for holiday in prefs.get("holidays", []):
            date.fromisoformat(holiday)
        for b in prefs.get("blocked", []):
            if date.fromisoformat(b["start"]) > date.fromisoformat(b.get("end") or b["start"]):
                raise ValueError
        if not 0 <= int(prefs.get("homeLag", 1)) <= 7 or not 0 <= int(prefs.get("buffer", 0)) <= 365:
            raise ValueError
        state = {}
        path = _file(root)
        if path.exists():
            data = path.read_bytes()
            state = json.loads(cipher.decrypt(data[:12], data[12:], None))
            # Never associate observations with a different watch after reordering.
            remap = {}
            for old_index, old in enumerate(state["trips"]):
                if old in trips:
                    remap[old_index] = trips.index(old)
                else:
                    matches = [i for i, t in enumerate(trips) if _same_search(old, t)]
                    if len(matches) == 1:
                        remap[old_index] = matches[0]
            for collection in ("history", "checks", "research"):
                kept = []
                for row in state[collection]:
                    if row["watch"] in remap:
                        row["watch"] = remap[row["watch"]]
                        kept.append(row)
                state[collection] = kept
            if state["trips"] != trips:
                for collection in ("cursor", "runs", "alerted"):
                    state[collection] = {
                        str(remap[int(i)]): value for i, value in state.get(collection, {}).items()
                        if int(i) in remap
                    }
        state.update(trips=trips, prefs=prefs)
        return {"trips": trips, "prefs": prefs, "state": state, "cipher": cipher, "owners": {}}
    except Exception:
        # Error text from JSON, date parsing or authentication can reveal secrets.
        raise ValueError("Private watch configuration or encrypted archive is invalid.") from None


def _windows(trip, prefs, today, horizon):
    lag = timedelta(days=int(prefs.get("homeLag", 1)))
    buffer = timedelta(days=int(prefs.get("buffer", 0)))
    blocked = [(date.fromisoformat(b["start"]) - buffer, date.fromisoformat(b.get("end") or b["start"]))
               for b in prefs.get("blocked", [])]
    holidays = set(prefs.get("holidays", []))
    first = max(date.fromisoformat(trip["start"]), today + timedelta(days=1))
    last = min(date.fromisoformat(trip["end"]), horizon)
    if trip.get("returnBy"):
        horizon = min(horizon, date.fromisoformat(trip["returnBy"]) - lag)
    # Prefix sums keep wide windows linear in the number of date pairs.
    working = [0]
    for i in range((horizon + lag - first).days + 1):
        day = first + timedelta(days=i)
        working.append(working[-1] + int(day.weekday() < 5 and day.isoformat() not in holidays))
    windows = []
    for i in range((last - first).days + 1):
        depart = first + timedelta(days=i)
        for nights in range(int(trip["min"]), min(int(trip["max"]), (horizon - depart).days) + 1):
            ret = depart + timedelta(days=nights)
            if any(ret + lag >= start and depart <= end for start, end in blocked):
                continue
            leave = working[i + nights + lag.days + 1] - working[i]
            windows.append((leave / (nights + 1) + leave * .01, depart, ret))
    return [(d, r) for _, d, r in sorted(windows)]


def _routes(trip):
    codes = list(dict.fromkeys(trip["airports"]))
    if not trip.get("openJaw") or len(codes) < 2:
        return codes
    routes = []
    for i, code in enumerate(codes):
        routes.extend([code, code + "-" + codes[(i + 1) % len(codes)]])
    routes.extend(c + "-" + codes[(i + step) % len(codes)]
                  for step in range(2, len(codes)) for i, c in enumerate(codes))
    return routes


def _candidates(context, index, today, horizon):
    state, trip = context["state"], context["trips"][index]
    windows = _windows(trip, context["prefs"], today, horizon)
    if not windows:
        return
    routes = _routes(trip)
    seen = {}
    for check in state.get("checks", []):
        if check["watch"] == index and check["status"] != "skipped":
            seen[check["dest"], check["depart"], check["ret"]] = check["status"]
    cursor = state.setdefault("cursor", {}).get(str(index), 0)
    if state.get("runs", {}).get(str(index), 0) % 2:
        valid = set(windows)
        latest = {}
        for row in state.get("history", []):
            key = (row["dest"], row["depart"], row["return"])
            if row["watch"] != index or seen.get(key) in ("no_match", "filtered"):
                continue
            dates = (date.fromisoformat(row["depart"]), date.fromisoformat(row["return"]))
            if dates in valid and row["dest"] in routes:
                latest[key] = row
        if latest:
            best = min(latest.values(), key=lambda r: r["price"])
            yield (best["dest"], date.fromisoformat(best["depart"]), date.fromisoformat(best["return"]), True)
    # Diagonal traversal varies both dates and airports without building their product.
    for offset in range(len(routes) * len(windows)):
        cycle, pos = divmod(cursor + offset, len(routes))
        depart, ret = windows[(cycle + pos) % len(windows)]
        yield (routes[pos], depart, ret, False)


def plan(context, today, limit, horizon_days):
    if not context or limit <= 0:
        return []
    state = context["state"]
    horizon = today + timedelta(days=horizon_days)
    n = len(context["trips"])
    pool = {(i + state.get("next", 0)) % n: None for i in range(n)}
    items = []
    context["owners"] = {}
    context["rechecks"] = set()
    while pool:
        for index in list(pool):
            if pool[index] is None:
                pool[index] = _candidates(context, index, today, horizon)
            for dest, depart, ret, recheck in pool[index]:
                item = ("_private", dest, "rt", depart, ret)
                key = f"{dest}|rt|{depart}|{ret}"
                if key in context["owners"]:
                    continue
                context["owners"][key] = index
                if recheck:
                    context["rechecks"].add(key)
                items.append(item)
                state["next"] = (index + 1) % n
                if len(items) == limit:
                    return items
                break
            else:
                del pool[index]
    return items


def settings(context, item):
    _, dest, trip_type, dep, ret = item
    trip = context["trips"][context["owners"][f"{dest}|{trip_type}|{dep}|{ret}"]]
    stops = int(trip.get("maxStops", -1))
    return {"airline": (trip.get("airline") or "").strip(), "adults": int(trip.get("party", 1)),
            "checked_bags": int(trip.get("bags", 0)), "max_stops": stops if stops >= 0 else None}


def _alerts(state, rows, notify):
    if not notify:
        return
    sent = state.setdefault("alerted", {})
    for i, trip in enumerate(state["trips"]):
        best = min((r for r in rows if r["watch"] == i), key=lambda r: r["price"], default=None)
        if not best or best["price"] >= sent.get(str(i), float("inf")):
            continue
        previous = min((r["price"] for r in state["history"] if r["watch"] == i), default=None)
        target = int(trip.get("budget") or 0) * best["party"]
        price = best["price"]
        if price <= target:
            reason = "Target reached"
        elif previous and price < previous:
            reason = f"New low (previously S${previous:,})"
        else:
            continue
        message = (f"<b>{escape(trip.get('name') or 'Private trip')} · {reason}</b>\n"
                   f"S${price:,} · {best['party']} adult(s) · {escape(best['dest'])}\n"
                   f"{best['depart']} to {best['return']} · {escape(best['airlines'])}\n"
                   "Confirm the party total and return details before booking.")
        if notify(message):
            sent[str(i)] = price


def finish(context, root, private_found, private_checks, now, notify, research_records):
    if not context:
        return
    state, owners = context["state"], context["owners"]
    first = research.cutoff(now)
    for collection, stamp in (("history", "checked_at"), ("checks", "checked_at"),
                              ("research", "observed_at")):
        state[collection] = [r for r in state.get(collection, [])
                             if datetime.fromisoformat(r[stamp]) >= first]
    rows = []
    for obs in private_found:
        index = owners[obs.key]
        trip = context["trips"][index]
        rows.append(dict(obs.to_row(), watch=index, party=int(trip.get("party", 1)),
                         bags=int(trip.get("bags", 0))))
    attempted = set()
    for check in private_checks:
        index = owners[check.key]
        state["checks"].append(dict(asdict(check), watch=index))
        if check.status != "skipped":
            attempted.add(str(index))
        if check.status != "skipped" and check.key not in context.get("rechecks", ()):
            cursor = state.setdefault("cursor", {})
            cursor[str(index)] = cursor.get(str(index), 0) + 1
    for index in attempted:
        runs = state.setdefault("runs", {})
        runs[index] = runs.get(index, 0) + 1
    for row in research_records:
        key = research.key(row)
        state["research"].append(dict(row, watch=owners[key]))
    _alerts(state, rows, notify)
    state["history"].extend(rows)
    state["updated_at"] = now.isoformat()
    raw = json.dumps(state, separators=(",", ":"), allow_nan=False).encode()
    nonce = os.urandom(12)
    payload = nonce + context["cipher"].encrypt(nonce, raw, None)
    path = _file(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_bytes(payload)
    temp.replace(path)
