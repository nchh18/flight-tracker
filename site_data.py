"""Build the public, self-contained dashboard and its optional weekly shortlist."""

import base64
import gzip
import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import research


# Singapore public holidays and observed days. Weekends are deduplicated in Rank.leave.
SG_HOLIDAYS = [
    "2027-01-01", "2027-02-06", "2027-02-07", "2027-02-08", "2027-03-10",
    "2027-03-26", "2027-05-01", "2027-05-17", "2027-05-20", "2027-08-09",
    "2027-10-28", "2027-12-25",
]
_HEALTH_FIELDS = (
    "status", "planned", "attempted", "completed", "found", "errors", "filtered",
    "no_match", "skipped", "stopped", "retries", "issues", "last_attempt",
    "last_success", "last_fare",
)
_BACKUP_COUNTS = ("requests", "fresh", "cached", "filtered", "errors", "sent", "limited")


def _public_health(health):
    public = {key: health[key] for key in _HEALTH_FIELDS if key in health}
    # Never publish raw provider data, booking links or private watch settings.
    backup = health.get("backup")
    if isinstance(backup, dict):
        counts = {}
        for key in _BACKUP_COUNTS:
            value = backup.get(key)
            if type(value) is int and value >= 0 and (key != "limited" or value <= 1):
                counts[key] = value
        if counts:
            public["backup"] = counts
    return public


def _compact(obj):
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _locations(cfg):
    regions, groups, targets = {}, {}, {}
    for key, region in cfg["regions"].items():
        group = region.get("group", "")
        settings = {**cfg.get("groups", {}).get(group, {}), **region}
        for code in region["airports"]:
            regions[code] = region.get("label", key)
            groups[code] = group
            targets[code] = [settings.get("one_way_target", 0), settings.get("round_trip_target", 0)]
    return regions, groups, targets


def _fare(o, targets, party, features):
    dest, _, back = o.dest.partition("-")
    trip = "multi" if back and back != dest else o.trip
    f = {
        "at": o.checked_at.isoformat(), "dest": dest, "trip": trip,
        "back": (back or dest) if o.ret else "", "depart": o.depart.isoformat(),
        "ret": o.ret.isoformat() if o.ret else "", "price": o.price,
        "airlines": o.airlines, "stops": o.stops, "party": party,
        "target": targets.get(dest, [0, 0])[int(bool(o.ret))],
    }
    if features is not None:
        # A subsequent scan can replace the itinerary even at the same price.
        item = features.get(o.key, {})
        if item.get("price") != o.price or datetime.fromisoformat(item["observed_at"]) != o.checked_at:
            item = {}
        for field in ("duration", "nonstop_min", "takeoff", "landing"):
            f[field] = item.get(field)
        f["via"] = item.get("via", [])
    return f


def _current(root, cfg, visible, now, today):
    days = int(cfg.get("dashboard", {}).get("lookback_days", 7))
    cutoff = now - timedelta(days=days)

    def recent(rows):
        latest = {}
        for o in rows:
            if o.depart > today and cutoff <= o.checked_at <= now:
                if o.key not in latest or o.checked_at >= latest[o.key].checked_at:
                    latest[o.key] = o
        return latest

    pending = recent(cfg.get("_unverified") or [])
    observations = [o for k, o in recent(visible).items() if k not in pending]
    features = research.features(root, now, days)
    regions, groups, targets = _locations(cfg)
    party = int(cfg.get("search", {}).get("adults", 1))
    data = {
        "days": days, "regions": regions, "groups": groups, "targets": targets,
        "fares": [_fare(o, targets, party, features) for o in observations],
        "pending": [_fare(o, targets, party, features) for o in pending.values()],
    }
    return observations, data


def build(root, cfg, history, visible, now, today, names):
    """Only public tracker fields belong in the page. No user watch settings or raw responses."""
    web = Path(root) / "web"
    _, data = _current(root, cfg, visible, now, today)
    health = cfg.get("_health") or {}
    rows = [[o.checked_at.isoformat(), o.dest, o.depart.isoformat(),
             o.ret.isoformat() if o.ret else "", o.price, o.airlines, o.stops] for o in history]
    archive = gzip.compress(_compact(rows).encode("ascii"), compresslevel=6, mtime=0)
    data.update(
        today=today.isoformat(), built=now.astimezone(timezone.utc).isoformat(),
        health=_public_health(health),
        names=names, holidays=SG_HOLIDAYS, archive=base64.b64encode(archive).decode("ascii"),
    )
    # Escape HTML delimiters in all untrusted strings, including closing script tags.
    raw = _compact(data)
    payload = raw.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
    markup = (web / "index.html").read_text(encoding="utf-8")
    css = (web / "style.css").read_text(encoding="utf-8")
    scripts = "\n;\n".join((web / name).read_text(encoding="utf-8")
                           for name in ("ranking.js", "planner.js", "vault.js", "app.js"))
    current = Path(root) / "docs" / "current.json"
    current.parent.mkdir(parents=True, exist_ok=True)
    temp = current.with_suffix(".tmp")
    temp.write_text(raw, encoding="utf-8")
    temp.replace(current)
    return (markup.replace("<!--CSS-->", f"<style>\n{css}\n</style>")
            .replace("<!--JS-->", f"<script>\nlet DATA = {payload};\n{scripts}\n</script>"))


def weekly(root, cfg, history, visible, now, today):
    """Use identical comparisons to the browser. Missing Node must not block the daily digest."""
    try:
        observations, data = _current(root, cfg, visible, now, today)
        routes = {o.dest for o in observations if o.trip == "rt" and "-" not in o.dest}
        if not routes:
            return []
        party = int(cfg.get("search", {}).get("adults", 1))
        payload = {
            "fares": data["fares"],
            "history": [_fare(o, data["targets"], party, None)
                        for o in history if o.trip == "rt" and o.dest in routes],
            "prefs": {"holidays": SG_HOLIDAYS, "homeLag": 1},
        }
        result = subprocess.run(
            ["node", str(Path(root) / "weekly_top.js")], input=_compact(payload),
            capture_output=True, encoding="utf-8", timeout=20, check=True,
        )
        return [(observations[row["index"]], row["score"], row["percentile"], row["leave"])
                for row in json.loads(result.stdout)]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, IndexError):
        return []
