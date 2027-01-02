"""One bounded request per lookup. Only explicit results can retire a prior fare."""

from __future__ import annotations

import json
import re
import traceback
import unicodedata
from functools import lru_cache
from urllib.parse import urlsplit

from fast_flights import FlightsNotFound
from fast_flights.fetcher import URL
from fast_flights.parser import parse_js
from primp import Client, TimeoutError as PrimpTimeoutError
from selectolax.lexbor import LexborHTMLParser


_MESSAGES = {
    "verification": "Fare source requested verification or consent.",
    "rate_limit": "Fare source rate limit reached.",
    "timeout": "Fare request timed out.",
    "network": "Could not reach the fare source.",
    "http": "Fare source returned an HTTP error.",
    "parse": "Fare response format was not recognised.",
    "incomplete": "Fare source returned no usable price data.",
}


class SearchError(Exception):
    """A log-safe failure. Never attach the response body, URL or raw exception."""

    def __init__(self, kind: str, message: str | None = None, retryable: bool | None = None):
        self.kind = kind
        self.retryable = kind in {"network", "timeout"} if retryable is None else retryable
        super().__init__(message or _MESSAGES.get(kind, "Fare search failed."))


def _is_verification(page, url: str) -> bool:
    location = urlsplit(url)
    if location.hostname == "consent.google.com" or location.path.startswith("/sorry/"):
        return True
    title = page.css_first("title")
    if title and title.text().strip().casefold().startswith(
        ("verifying", "verify you", "are you a robot", "before you continue", "unusual traffic")
    ):
        return True
    if page.css_first(
        'form#captcha-form, .g-recaptcha, iframe[src*="/recaptcha/"], form[action*="/sorry/"]'
    ) is not None:
        return True
    # A challenge may also include a data script. Ignore JS strings that
    # describe the challenge on an otherwise normal results page.
    if "unusual" in page.text().casefold():
        visible = page.clone()
        visible.strip_tags(["script", "style", "template"])
        words = visible.text(separator=" ", strip=True).casefold().split()
        return "unusual traffic from your computer network" in " ".join(words)
    return False


def _supply_empty_directory(payload: list) -> bool:
    """parse_js:60 reads this search-wide index before inspecting the fares."""
    block = payload[7] if len(payload) > 7 else None
    if block is not None and not isinstance(block, list):
        return False
    block = block or []
    directory = block[1] if len(block) > 1 else None
    if directory is not None and (not isinstance(directory, list) or len(directory) >= 2):
        return False
    if len(payload) < 4 or not any(group and group[0] for group in payload[2:4]):
        # An incomplete response must never retire an existing quote.
        raise SearchError("parse", f"No usable fare groups or directory ({len(payload)} fields).")
    payload.extend([None] * (8 - len(payload)))
    block.extend([None] * (2 - len(block)))
    payload[7] = block
    block[1] = [directory[0] if directory else [], []]
    return True


def _normalise_optional_data(script: str) -> tuple[str, bool] | None:
    """Adapt optional fields only after the pinned parser fails.

    Never drop an itinerary or infer prices, flight details or the carrier
    directory. The same parser must still accept the entire result.
    """
    _, marker, raw = script.partition("data:")
    if not marker:
        return None
    raw = raw.lstrip()
    decoder = json.JSONDecoder()
    payload, end = decoder.raw_decode(raw)
    tail = raw[end:].strip()
    match = re.match(r",\s*sideChannel\s*:\s*", tail)
    if not isinstance(payload, list) or not match:
        return None
    side, stop = decoder.raw_decode(tail, match.end())
    if not isinstance(side, dict) or tail[stop:].strip() not in ("});", "})"):
        return None
    # parse_js splits on the last comma, which can be inside sideChannel.
    changed = "," in tail[1:]
    directory_missing = script.lstrip().startswith("AF_initDataCallback(") and _supply_empty_directory(payload)
    for section in payload[2:4]:
        if not section:
            continue
        for row in section[0] or []:
            flight = row[0]
            if not isinstance(flight, list) or len(flight) < 22:
                return None
            # fast-flights reads emissions at [22][7:9] unconditionally.
            # Missing measurements must remain unknown in the archive.
            if len(flight) == 22:
                flight.append(None)
            extras = flight[22]
            if extras is None or (isinstance(extras, list) and len(extras) < 9):
                extras = extras or []
                flight[22] = extras + [None] * (9 - len(extras))
                changed = True
    if changed or directory_missing:
        adapted = "data:" + json.dumps(payload, separators=(",", ":"), allow_nan=False) + ",sideChannel:{}"
        return adapted, directory_missing
    return None


def _parse_script(script: str):
    if re.search(r"""\berrorHasStatus["']?\s*:\s*true\b""", script):
        raise SearchError("incomplete", "Fare source reported an unresolved search.")
    if "data:" not in script:
        raise SearchError("parse", "Fare script has no data marker.")
    if script.lstrip().startswith("AF_initDataCallback(") and not script.rstrip().endswith(("});", "})")):
        raise SearchError("parse", "Truncated fare callback.")
    directory_missing = False
    try:
        results = parse_js(script)
    except (IndexError, TypeError, json.JSONDecodeError):
        # Local only. Never repeat a request to recover optional fields.
        normalised = _normalise_optional_data(script)
        if normalised is None:
            raise
        script, directory_missing = normalised
        results = parse_js(script)
        if not directory_missing:
            print("Parsed fare callback after normalising optional metadata locally.")
    if not results and (directory_missing or not _explicitly_empty(script)):
        raise SearchError("incomplete")
    return results, directory_missing


def _explicitly_empty(script: str) -> bool:
    # The upstream parser collapses missing groups and empty arrays into [].
    # Check its two groups only on the empty path, never parse a priced page twice.
    payload = json.loads(script.split("data:", 1)[1].rsplit(",", 1)[0])
    return any(group and group[0] == [] for group in payload[2:4])


def _read_response(response, query):
    status = response.status_code
    if status == 429:
        raise SearchError("rate_limit")
    if status == 403:
        raise SearchError("verification", "Fare source refused access (HTTP 403).")
    if status in (408, 504):
        raise SearchError("timeout")
    if status != 200:
        raise SearchError("http", f"Fare source returned HTTP {status:d}.", retryable=status in (500, 502, 503))

    body = response.text
    page = LexborHTMLParser(body or "")
    if _is_verification(page, str(response.url)):
        raise SearchError("verification")
    if not body or not body.strip():
        raise SearchError("incomplete", "Empty fare response.")

    data = page.css_first(r"script.ds\:1")
    if data is None:
        raise SearchError("parse", "Expected fare data script is missing.")

    results, directory_missing = _parse_script(data.text())
    if not results:
        return results
    priced = [fare for fare in results if type(fare.price) is int and fare.price > 0]
    if not priced:
        raise SearchError("incomplete")
    # Missing segments must not become a zero-stop fare. Missing carrier names
    # would allow a quote to pass an exclusion rule without being checked.
    for fare in priced:
        if not fare.flights or not isinstance(fare.airlines, list) or not fare.airlines:
            raise SearchError("incomplete", "Missing flight segments or carrier names.")
        if any(not isinstance(name, str) or not name.strip() for name in fare.airlines):
            raise SearchError("incomplete", "Missing carrier name.")
        if directory_missing:
            leg = query.flight_data[0]
            if (fare.flights[0].from_airport.code != leg.from_airport.airport
                    or fare.flights[-1].to_airport.code != leg.to_airport.airport
                    or fare.flights[0].departure.date != tuple(map(int, leg.date.split("-")))):
                raise SearchError("incomplete", "Cannot confirm route and departure without directory.")
            if any(len(name) < 3 or re.fullmatch(r"[a-z0-9]{2}\d{1,4}", name)
                   for name in map(_key, fare.airlines)):
                raise SearchError("incomplete", "Cannot confirm carrier names without directory.")
    if directory_missing:
        print("Validated priced itineraries without the optional carrier directory.")
    return results


def fetch_results(query):
    """Return fast-flights results, or [] for an explicit, valid no-match.

    Keep the HTTP status and page title for classification before using the
    pinned fast-flights parser. Do not retry or interact with challenge pages.
    """
    try:
        params = query.params()
    except Exception:
        raise SearchError("parse", "Could not build the fare query.") from None
    try:
        # Mirror the pinned fast_flights.fetcher default request. Its helper
        # drops the HTTP status and final URL, so inspect the response here.
        client = Client(
            impersonate="chrome_145", impersonate_os="macos", referer=True,
            cookie_store=True, timeout=20, https_only=True,
        )
        response = client.get(URL, params=params)
    except Exception as exc:
        # primp can report a network timeout through a generic request error.
        timeout = isinstance(exc, (TimeoutError, PrimpTimeoutError)) or re.search(r"timed?\s*out", str(exc), re.I)
        raise SearchError("timeout" if timeout else "network") from None
    try:
        return _read_response(response, query)
    except SearchError:
        raise
    except FlightsNotFound:
        # The library raises this for Google's generic errorHasStatus response.
        raise SearchError("incomplete", "Fare source reported an unresolved search.") from None
    except json.JSONDecodeError:
        raise SearchError("parse", "Invalid JSON in the fare callback.") from None
    except Exception as exc:
        # Only static stage names, a numeric source line and a bounded type.
        # Raw exception messages may include the entire response or URL.
        kind = type(exc).__name__ if type(exc) in (IndexError, TypeError, ValueError, KeyError) else "unexpected"
        frames = traceback.extract_tb(exc.__traceback__)
        stage = next((f"parse_js:{f.lineno}" for f in frames if f.name == "parse_js"), "response")
        raise SearchError("parse", f"Unrecognised fare format at {stage} ({kind}).") from None


# Known variants in saved fares. These aliases only apply when the user
# excludes a member of the group. No permanent built-in carrier blacklist.
_ALIASES = (
    ("HK Express", "Hong Kong Express", "Hong Kong Express Airways", "UO"),
    ("Scoot", "TR"),
    ("Vietjet", "Vietjet Air", "VJ"),
    ("T'way Air", "T'way", "TW"),
)


def _fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def _key(text: str) -> str:
    return "".join(c for c in _fold(text) if c.isalnum())


@lru_cache(maxsize=32)
def _matcher(names: tuple[str, ...]) -> re.Pattern | None:
    keys = {_key(name) for name in names} - {""}
    if not keys:
        return None
    for group in _ALIASES:
        equivalents = {_key(name) for name in group}
        if keys & equivalents:
            keys.update(equivalents)
    # Preserve word boundaries, but tolerate optional spacing and punctuation
    # within a brand, e.g. AirAsia, Air Asia, Air-Asia or T’way.
    patterns = [key + r"\d{0,4}" if len(key) == 2 else r"[\W_]*".join(key) for key in sorted(keys)]
    return re.compile(r"\b(?:" + "|".join(patterns) + r")\b")


def airline_excluded(cfg: dict, airlines: str, *, metadata=None) -> bool:
    """Match carrier names or codes. The optional directory is search-wide.

    Only use a directory code when its name matches one of the airlines in
    this result, never assume all airlines in metadata flew the itinerary.
    """
    matcher = _matcher(tuple(cfg.get("search", {}).get("exclude_airlines", ())))
    if matcher is None:
        return False
    names = [_fold(name) for name in airlines.split(",")]
    if any(matcher.search(name) for name in names):
        return True
    if metadata is None:
        return False
    if not metadata.airlines and any(len(_key(n)) == 2 for n in cfg["search"]["exclude_airlines"]):
        raise SearchError("incomplete", "Missing carrier directory for code exclusions.")
    actual = {_key(name) for name in names}
    return any(
        _key(entry.name) in actual and matcher.fullmatch(_fold(entry.code))
        for entry in metadata.airlines
        if entry.name and entry.code
    )
