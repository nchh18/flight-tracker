"""One bounded request per lookup. Only explicit results can retire a prior fare."""

from __future__ import annotations

import json
import re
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
    return page.css_first(
        'form#captcha-form, .g-recaptcha, iframe[src*="/recaptcha/"], form[action*="/sorry/"]'
    ) is not None


def _explicitly_empty(script: str) -> bool:
    # The upstream parser collapses missing groups and empty arrays into [].
    # Check its two groups only on the empty path, never parse a priced page twice.
    payload = json.loads(script.split("data:", 1)[1].rsplit(",", 1)[0])
    return any(group and group[0] == [] for group in payload[2:4])


def _read_response(response):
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
        # Avoid matching challenge-related strings embedded in ordinary JS.
        if "unusual traffic from your computer network" in page.text().casefold():
            raise SearchError("verification")
        raise SearchError("parse", "Expected fare data script is missing.")

    script = data.text()
    results = parse_js(script)
    if not results and _explicitly_empty(script):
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
        return _read_response(response)
    except SearchError:
        raise
    except FlightsNotFound:
        # The library raises this for Google's generic errorHasStatus response.
        raise SearchError("incomplete", "Fare source reported an unresolved search.") from None
    except Exception:
        raise SearchError("parse") from None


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
    actual = {_key(name) for name in names}
    return any(
        _key(entry.name) in actual and matcher.fullmatch(_fold(entry.code))
        for entry in metadata.airlines
        if entry.name and entry.code
    )
