"""Offline WhentoFly request and eligibility checks with synthetic fares."""

from collections import Counter
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import whentofly as w


START = datetime(2027, 2, 1, 2, 30, tzinfo=timezone.utc)
END = START + timedelta(seconds=8)
DEP = date(2027, 4, 1)
TRIP = w.Search("SIN", "ICN", DEP, DEP + timedelta(days=3), DEP + timedelta(days=10), 2, 500, (5, 7))
CFG = {"search": {"exclude_airlines": ["Scoot"], "max_stops": 1}}
LINK = "https://whentofly.io/book/sample-1?ch=" + w.CHANNEL


def fare(**fields):
    row = dict(origin_airport="SIN", destination_airport="ICN",
               return_origin_airport="ICN", return_destination_airport="SIN",
               departure_date="2027-04-01", return_date="2027-04-07", nights_at_destination=5,
               transfers=0, return_transfers=0, airline="SQ", airline_name="Singapore Airlines",
               flight_numbers=["SQ101"], return_flight_numbers=["SQ102"],
               gate="Kiwi.com", action_provenance={"kind": "kiwi_direct"}, book_url=LINK,
               price_checked_at=END.isoformat(), self_transfer=False, cabin="economy",
               price_scope="per_adult", price={"amount": 500, "currency": "SGD"},
               party_total_estimate={"party": {"adults": 2, "seats": 2, "children": 0, "infants": 0}})
    return {**row, **fields}


class BackupFares(unittest.TestCase):
    def parse(self, *rows, search=TRIP, **meta):
        self.stats = Counter()
        data = {"metadata": {"cached": False, "freshness": "live_kiwi", **meta}, "results": list(rows)}
        return w.parse(data, CFG, search, START, END, self.stats)

    def test_lowest_eligible_price_per_adult_and_original_link(self):
        quote = self.parse(fare(), fare(price={"amount": 450.50, "currency": "SGD"}),
                           fare(price={"amount": 20, "currency": "SGD"}, return_flight_numbers=["TR12"]))
        self.assertEqual((quote.price, quote.airlines, quote.url), (450.50, "Singapore Airlines", LINK))
        self.assertEqual(self.stats["filtered"], 1)
        self.assertIn(LINK, quote.message())
        self.assertIn("10:30", quote.message())
        self.assertEqual(self.parse(fare()).price, 500)
        self.assertIsNone(self.parse(fare(price={"amount": 500.01, "currency": "SGD"})))
        self.assertEqual(self.stats["fresh"], 1)

    def test_cached_quote_cannot_alert_even_with_live_label(self):
        self.assertIsNone(self.parse(fare(), cached=True))
        self.assertIsNone(self.parse(fare(), freshness="cached_indicators"))
        for stamp in (None, "bad", "2027-02-01T02:30:01", (START - timedelta(minutes=1)).isoformat(),
                      (END + timedelta(seconds=1)).isoformat()):
            self.assertIsNone(self.parse(fare(price_checked_at=stamp, found_at=END.isoformat())))
            self.assertEqual(self.stats["cached"], 1)
        self.assertIsNone(self.parse(fare(gate="Unknown"), fare(action_provenance={"kind": "serp_direct"})))

    def test_source_failures_are_distinct_from_no_fares(self):
        for meta in ({"cached": "false"}, {"failed_months": ["2027-04"]},
                     {"refresh_hint": {"pending": ["kiwi_fares"]}},
                     {"hints": [{"kind": "live_kiwi_checked", "failed_spans": ["2027-04"]}]},
                     {"hints": [{"live_source": {"failed_lookups": 1}}]},
                     {"hints": [{"live_source": {"reached": False}}]}):
            with self.subTest(meta=meta), self.assertRaises(ValueError):
                self.parse(fare(), **meta)
        self.assertIsNone(self.parse(hints=[{"live_source": {"not_made": [{"reason": "tag_daily_limit"}]}}]))
        self.assertEqual(self.stats["limited"], 1)

    def test_invalid_or_ambiguous_results(self):
        for change in (
            dict(departure_date="2027-04-05"), dict(return_date="2027-04-12"), dict(return_date=None),
            *(dict(nights_at_destination=n) for n in (4, None, 8, 5.5)),
            dict(relaxed=["dates"]), dict(outside_requested_window=True), dict(return_origin_airport="NRT"),
            dict(destination_airport="NRT"), dict(self_transfer=None), dict(self_transfer=True),
            dict(return_transfers=2, return_flight_numbers=["SQ1", "SQ2", "SQ3"]),
            dict(return_flight_numbers=None), dict(cabin="business"), dict(party_total_estimate=None),
            dict(party_total_estimate={"party": {"adults": 1, "seats": 1, "children": 0, "infants": 0}}),
            dict(price_scope="party"), dict(price={"amount": 1, "currency": "USD"}),
            dict(price_provenance={"provider": "travelpayouts"}),
            *(dict(price={"amount": n, "currency": "SGD"}) for n in (0, -1, True, float("nan"), "5")),
            *(dict(book_url=u) for u in ("http://whentofly.io/book/test", "https://whentofly.io.evil/book/test",
                                         LINK.replace("sample-1", ".."), LINK + "&extra=1", LINK + '"><b>bad</b>')),
        ):
            with self.subTest(change=change):
                self.assertIsNone(self.parse(fare(**change)))

    def test_one_way_and_fixed_return(self):
        single = replace(TRIP, adults=1, end=DEP, latest=None, nights=None)
        row = fare(return_date=None, nights_at_destination=None, party_total_estimate=None, return_transfers=None,
                   return_origin_airport=None, return_destination_airport=None, return_flight_numbers=None)
        self.assertIsNone(self.parse(row, search=single).back)
        self.assertEqual(single.params(CFG)["one_way"], "true")
        self.assertNotIn("max_transfers", single.params({"search": {"max_stops": None}}))
        fixed = replace(TRIP, end=DEP, nights=None)
        self.assertEqual(fixed.params(CFG)["min_days"], 10)
        self.assertIsNone(self.parse(fare(), search=fixed))
        self.assertEqual(self.parse(fare(return_date="2027-04-11", nights_at_destination=9), search=fixed).back,
                         fixed.latest)

    @patch("whentofly.build_opener")
    def test_lookup_uses_route_filters_without_budget_or_redirects(self, opener):
        request = opener.return_value.open
        request.return_value.__enter__.return_value.read.return_value = b'{"metadata":{"cached":false},"results":[]}'
        self.assertIsNone(w.lookup(CFG, TRIP, Counter()))
        request.assert_called_once()
        url = urlsplit(request.call_args.args[0].full_url)
        self.assertEqual((url.scheme, url.netloc, url.path), ("https", "whentofly.io", "/search"))
        params = parse_qs(url.query)
        for key, value in {"from": "airport:SIN", "to": "airport:ICN", "latest": "2027-04-11",
                           "min_days": "5", "max_days": "7", "trip_length": "nights", "adults": "2",
                           "self_transfer": "false", "sellers": "false", "verify": "false",
                           "currency": "SGD", "max_transfers": "1"}.items():
            self.assertEqual(params[key], [value])
        self.assertNotIn(str(TRIP.target), url.query)
        self.assertIsNone(opener.call_args.args[0].redirect_request())
