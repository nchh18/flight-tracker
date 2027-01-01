"""Point-in-time samples for future fare analysis. No raw responses or credentials.

Prices cover the requested trip. Times and segments describe only the outbound
itinerary exposed by the provider. Airport times are local, observations UTC.
"""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from statistics import median
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


_ZONES = {
    code: zone
    for zone, codes in {
        "Asia/Singapore": "SIN", "Asia/Bangkok": "BKK DMK HKT CNX",
        "Asia/Ho_Chi_Minh": "SGN HAN DAD", "Asia/Hong_Kong": "HKG",
        "Asia/Taipei": "TPE", "Asia/Shanghai": "PEK PVG CAN SZX",
        "Asia/Tokyo": "HND NRT KIX FUK CTS", "Asia/Seoul": "ICN PUS",
        "Australia/Sydney": "SYD", "Australia/Melbourne": "MEL",
        "Australia/Brisbane": "BNE", "Australia/Perth": "PER",
        "Pacific/Auckland": "AKL CHC", "Europe/Lisbon": "LIS OPO",
        "Europe/Madrid": "MAD BCN", "Europe/Paris": "CDG NCE ORY SXB",
        "Europe/Dublin": "DUB", "Europe/Amsterdam": "AMS", "Europe/Brussels": "BRU",
        "Europe/Berlin": "FRA MUC BER DUS HAM STR CGN NUE HAJ LEJ DRS",
        "Europe/Luxembourg": "LUX", "Europe/Rome": "FCO MXP",
        "Europe/Athens": "ATH", "Europe/Zagreb": "ZAG DBV", "Europe/Ljubljana": "LJU",
        "Europe/Vienna": "VIE SZG INN", "Europe/Prague": "PRG", "Europe/Budapest": "BUD",
        "Europe/Copenhagen": "CPH BLL", "Europe/Stockholm": "ARN", "Europe/Helsinki": "HEL",
        "Atlantic/Reykjavik": "KEF", "Europe/Oslo": "OSL", "Europe/London": "LHR",
        "Europe/Istanbul": "IST", "Europe/Zurich": "ZRH GVA BSL",
        "Europe/Warsaw": "WAW KRK WRO GDN POZ", "America/Los_Angeles": "LAX SFO SEA",
        "America/New_York": "JFK",
    }.items()
    for code in codes.split()
}


def cutoff(now):
    """Inclusive rolling two-calendar-year boundary, clamping leap day."""
    try:
        return now.replace(year=now.year - 2)
    except ValueError:
        return now.replace(year=now.year - 2, day=28)


def _local(value):
    try:
        return datetime(*value.date, *value.time).isoformat(timespec="minutes")
    except (AttributeError, ValueError, TypeError, OverflowError):
        return None


def _utc(local, airport):
    if not local or airport not in _ZONES:
        return None
    try:
        zone = ZoneInfo(_ZONES[airport])
    except ZoneInfoNotFoundError:
        return None
    wall = datetime.fromisoformat(local).replace(tzinfo=zone)
    # A local clock reading alone cannot disambiguate gaps or folds at DST.
    if wall.utcoffset() != wall.replace(fold=1).utcoffset():
        return None
    return wall.astimezone(timezone.utc)


def _segment(segment):
    minutes = getattr(segment, "duration", None)
    return {
        "from": getattr(getattr(segment, "from_airport", None), "code", None),
        "to": getattr(getattr(segment, "to_airport", None), "code", None),
        "departure": _local(getattr(segment, "departure", None)),
        "arrival": _local(getattr(segment, "arrival", None)),
        "duration": minutes if type(minutes) is int and minutes > 0 else None,
        "aircraft": getattr(segment, "plane_type", None),
    }


def _option(fare):
    parts = [_segment(s) for s in fare.flights]
    total = airborne = None
    if parts:
        start = _utc(parts[0]["departure"], parts[0]["from"])
        end = _utc(parts[-1]["arrival"], parts[-1]["to"])
        if all(p["duration"] for p in parts):
            airborne = sum(p["duration"] for p in parts)
        if len(parts) == 1 and airborne:
            total = airborne
        elif start and end and end > start:
            elapsed = int((end - start).total_seconds() // 60)
            if airborne is None or elapsed >= airborne:
                total = elapsed
    return {
        "price": fare.price, "airlines": fare.airlines, "segments": parts,
        "duration": total, "stops": len(parts) - 1 if parts else None,
        "connection_minutes": total - airborne if total and airborne else None,
        "carbon_g": getattr(getattr(fare, "carbon", None), "emission", None),
    }


def _sample(ordered, best, direct):
    """Keep the chosen fare, the cheapest nonstop, then the cheapest distinct offers."""
    if best is None:
        return []
    rows = []
    for candidate in (best, direct, *ordered):
        if candidate is None:
            continue
        row = _option(candidate)
        if row not in rows:
            rows.append(row)
        if len(rows) == 3:
            break
    return rows


def capture(cfg, dest, depart, ret, results, eligible, best, observed_at, return_from=None):
    """Capture only a completed search. Never label a source error as no availability."""
    s = cfg["search"]
    origin = s["origin"]
    observed = observed_at.astimezone(timezone.utc)
    try:
        home = ZoneInfo(_ZONES[origin])
    except (KeyError, ZoneInfoNotFoundError):
        home = timezone(timedelta(hours=8)) if origin == "SIN" else timezone.utc
    ordered = sorted(eligible, key=lambda f: f.price)
    prices = [f.price for f in ordered]
    direct = next((f for f in ordered if len(f.flights) == 1), None)
    excluded = sorted(s.get("exclude_airlines", ()))
    return {
        "schema": 1, "source": "google_flights", "observed_at": observed.isoformat(),
        "origin": origin, "dest": dest, "trip": "rt" if ret else "ow",
        "depart": depart.isoformat(), "return": ret.isoformat() if ret else None,
        "return_from": (return_from or dest) if ret else None,
        "days_ahead": (depart - observed.astimezone(home).date()).days,
        "nights": (ret - depart).days if ret else None,
        "currency": s.get("currency", "SGD"), "cabin": s.get("cabin", "economy"),
        "adults": int(s.get("adults", 1)), "max_stops": s.get("max_stops"),
        "checked_bags": int(s.get("checked_bags") or 0), "airline": s.get("airline") or None,
        "hide_self_transfer": bool(s.get("hide_self_transfer", True)),
        "excluded_count": len(excluded),
        "exclusions_id": sha256(json.dumps(excluded).encode()).hexdigest()[:16],
        "status": "available" if best is not None else ("filtered" if results else "no_match"),
        "results": len(results),
        "priced": sum(type(f.price) is int and f.price > 0 for f in results),
        "eligible": len(prices), "distinct_prices": len(set(prices)),
        "min": prices[0] if prices else None,
        "median": median(prices) if prices else None,
        "max": prices[-1] if prices else None,
        "nonstop_min": direct.price if direct else None,
        "segments_scope": "outbound", "options": _sample(ordered, best, direct),
    }


def _month_files(directory):
    return directory.glob("[0-9][0-9][0-9][0-9]-[0-9][0-9].jsonl")


def _read(path):
    if path.exists():
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                if line.strip():
                    yield json.loads(line)


def key(row):
    dest = row["dest"]
    if "-" not in dest and row["return_from"] and row["return_from"] != dest:
        dest += "-" + row["return_from"]
    return f"{dest}|{row['trip']}|{row['depart']}|{row['return'] or ''}"


def archive(root, records, now):
    """Atomically update affected UTC months under repo root, including on empty runs.

    Only public scan records belong under a public repository. The caller owns
    the tracker lock. Leave malformed files intact for inspection and recovery.
    """
    directory = Path(root) / "data" / "research"
    first = cutoff(now.astimezone(timezone.utc)).isoformat()
    changes = defaultdict(dict)
    for row in records:
        stamp = row["observed_at"]
        if stamp >= first:
            changes[stamp[:7]][(stamp, key(row))] = row
    for path in _month_files(directory):
        if path.stem < first[:7]:
            path.unlink()
        elif path.stem == first[:7]:
            changes.setdefault(path.stem, {})
    for month, new in changes.items():
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / (month + ".jsonl")
        temp = NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                  dir=directory, delete=False)
        try:
            with temp:
                for row in _read(path):
                    stamp = row["observed_at"]
                    if stamp >= first and (stamp, key(row)) not in new:
                        temp.write(json.dumps(row, separators=(",", ":"), allow_nan=False) + "\n")
                for row in new.values():
                    temp.write(json.dumps(row, separators=(",", ":"), allow_nan=False) + "\n")
            if os.path.getsize(temp.name):
                os.replace(temp.name, path)
            else:
                path.unlink(missing_ok=True)
        finally:
            Path(temp.name).unlink(missing_ok=True)


def features(root, now, days=30):
    """Latest public quote details for dashboard joins. Require matching observed_at."""
    directory = Path(root) / "data" / "research"
    end = now.astimezone(timezone.utc)
    first = (end - timedelta(days=days)).isoformat()
    latest = {}
    for path in _month_files(directory):
        if path.stem < first[:7]:
            continue
        for row in _read(path):
            stamp = row["observed_at"]
            if not first <= stamp <= end.isoformat():
                continue
            route = key(row)
            if route in latest and latest[route]["observed_at"] >= stamp:
                continue
            chosen = row["options"][0] if row["options"] else {}
            parts = chosen.get("segments", [])
            via = []
            for inbound, outbound in zip(parts, parts[1:]):
                via.append(inbound["to"])
                if inbound["to"] != outbound["from"]:
                    via.append(outbound["from"])
            latest[route] = {
                "observed_at": stamp, "price": chosen.get("price"),
                "duration": chosen.get("duration"), "nonstop_min": row["nonstop_min"],
                "takeoff": parts[0]["departure"] if parts else None,
                "landing": parts[-1]["arrival"] if parts else None,
                "via": [code for code in via if code],
            }
    return {k: v for k, v in latest.items() if v["price"] is not None}
