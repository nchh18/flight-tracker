"""Small, read-only WhentoFly client. No provider payloads leave this module."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import html
import json
import math
import re
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from backup_carriers import carriers


CHANNEL = "out-sin-fare-tracker"
SGT = timezone(timedelta(hours=8))


@dataclass(frozen=True)
class Search:
    origin: str
    dest: str
    start: date
    end: date  # last allowed departure
    latest: date | None  # last allowed return, None for one-way
    adults: int
    target: float
    nights: tuple[int, int] | None = None

    def params(self, cfg):
        p = {"from": "airport:" + self.origin, "to": "airport:" + self.dest,
             "earliest": self.start, "latest": self.latest or self.end,
             "adults": self.adults, "cabin": "economy", "currency": "SGD",
             "self_transfer": "false", "sellers": "false", "verify": "false",
             "ch": CHANNEL, "top_n": 15}
        if self.latest:
            days = (self.latest - self.start).days
            low, high = self.nights or (days, days)
            p.update(min_days=low, max_days=high, trip_length="nights" if self.nights else "days")
        else:
            p["one_way"] = "true"
        if cfg["search"].get("max_stops") is not None:
            p["max_transfers"] = cfg["search"]["max_stops"]
        return p


@dataclass(frozen=True)
class Quote:
    search: Search
    depart: date
    back: date | None
    price: float
    airlines: str
    checked: datetime
    url: str

    def message(self):
        s = self.search
        dates = str(self.depart) + (f" → {self.back}" if self.back else " · one-way")
        link = html.escape(self.url, quote=True)
        return (f"<b>WhentoFly backup · {s.origin} → {s.dest}</b>\n"
                f"{dates} · {s.adults} adult(s) · economy\n"
                f'<a href="{link}">S${self.price:,.2f} per adult</a> · {html.escape(self.airlines)}\n'
                f"Quote checked {self.checked.astimezone(SGT):%d %b %H:%M} SGT. "
                "Confirm the total, operating airlines and baggage before booking. "
                "WhentoFly may earn a commission.")


def _eligible(row, cfg, s, checked):
    returning = s.latest is not None
    source = (row.get("price_provenance") or {}).get("provider")
    if ((source is not None and source not in {"kiwi_mcp", "kiwi", "kiwi.com"})
            or row.get("outside_requested_window") or row.get("relaxed")
            or row.get("self_transfer") is not False or row.get("cabin") != "economy"
            or row.get("origin_airport") != s.origin or row.get("destination_airport") != s.dest
            or row.get("price_scope") != "per_adult" or row["price"]["currency"] != "SGD"):
        return
    if returning and (row.get("return_origin_airport") != s.dest
                      or row.get("return_destination_airport") != s.origin):
        return
    if not returning and any(row.get(k) is not None for k in (
            "return_origin_airport", "return_destination_airport", "return_transfers")):
        return
    dep = date.fromisoformat(row["departure_date"])
    back = date.fromisoformat(row["return_date"]) if row["return_date"] else None
    if not s.start <= dep <= s.end or (back is not None) != returning:
        return
    if s.nights:
        nights = row["nights_at_destination"]
        if not (type(nights) is int and dep < back <= s.latest and s.nights[0] <= nights <= s.nights[1]):
            return
    elif back != s.latest:
        return
    party = (row.get("party_total_estimate") or {}).get("party")
    if (s.adults > 1 or party is not None) and party != {
            "adults": s.adults, "seats": s.adults, "children": 0, "infants": 0}:
        return
    names = carriers(row, cfg, returning)
    cap = cfg["search"].get("max_stops")
    if not names or (cap is not None and (row["transfers"] > cap or
                                          (returning and row["return_transfers"] > cap))):
        return
    amount, url = row["price"]["amount"], row["book_url"]
    if type(amount) not in (float, int) or not math.isfinite(amount) or amount <= 0:
        return
    if not re.fullmatch(r"https://whentofly\.io/book/[A-Za-z0-9_-][A-Za-z0-9._~-]*(?:\?ch=" + CHANNEL + r")?", url):
        return
    return Quote(s, dep, back, amount, names, checked, url)


def parse(data, cfg, search, start, end, stats):
    """Check the row's observation time. A 'live' result can itself be cached."""
    meta, rows = data["metadata"], data["results"]
    if not isinstance(rows, list) or type(meta["cached"]) is not bool:
        raise ValueError("Unexpected response shape")
    for hint in meta.get("hints", []):
        source = hint.get("live_source") or {}
        if source.get("not_made"):
            stats["limited"] = 1
        if (source.get("failed_lookups") or source.get("reached") is False
                or hint.get("fare_source") or hint.get("failed_spans")):
            raise ValueError("Provider unavailable")
    if meta.get("failed_months") or (meta.get("refresh_hint") or {}).get("pending"):
        raise ValueError("Incomplete response")
    offers = []
    for row in rows:
        try:
            checked = datetime.fromisoformat(row.get("price_checked_at") or "")
            # Reject mixed saved and live responses conservatively. A live
            # timestamp can also occur when a saved price was observed again.
            fresh = (not meta["cached"] and meta.get("freshness") != "cached_indicators"
                     and start.replace(microsecond=0) <= checked <= end)
        except (AttributeError, TypeError, ValueError):
            fresh = False
        if not fresh:
            stats["cached"] += 1
            continue
        try:
            action = (row.get("action_provenance") or {}).get("kind")
            quote = (_eligible(row, cfg, search, checked)
                     if row.get("gate") == "Kiwi.com" and action in {"kiwi_direct", "kiwi_search_handoff"}
                     else None)
        except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
            quote = None
        if quote:
            stats["fresh"] += 1
            if quote.price <= search.target:
                offers.append(quote)
        else:
            stats["filtered"] += 1
    return min(offers, key=lambda x: x.price, default=None)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def lookup(cfg, search, stats):
    request = Request("https://whentofly.io/search?" + urlencode(search.params(cfg)),
                      headers={"User-Agent": "SIN-Fare-Tracker/1.0", "Accept": "application/json"})
    start = datetime.now(timezone.utc)
    with build_opener(_NoRedirect()).open(request, timeout=16) as response:
        data = json.loads(response.read(2_000_000))
    return parse(data, cfg, search, start, datetime.now(timezone.utc), stats)
