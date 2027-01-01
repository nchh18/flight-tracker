"""Offline checks using the installed fast-flights parser and synthetic data."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import primp

from fare_source import SearchError, airline_excluded, fetch_results


def itinerary(price, carrier="Example Airways"):
    segment = [None] * 22
    segment[3:7] = ["SIN", "Singapore", "Seoul", "ICN"]
    segment[8], segment[10] = [10], [17, 30]
    segment[11], segment[17] = 390, "Example plane"
    segment[20] = segment[21] = [2027, 4, 2]
    flight = [None] * 23
    flight[:3] = ["nonstop", [carrier], [segment]]
    flight[22] = [None] * 7 + [100, 100]
    # Reproduce the short price array that crashed the released parser.
    return [flight, [[None] if price is None else [None, price]]]


def page(best=None, other=None):
    payload = [None] * 8
    payload[2], payload[3] = best, other
    payload[7] = [None, [[], [["XY", "Example Airways"], ["UO", "Hong Kong Express"]]]]
    return f'<script class="ds:1">data:{json.dumps(payload)},ignored</script>'


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.query = Mock()
        self.query.params.return_value = {"curr": "SGD"}
        client = patch("fare_source.Client")
        self.client = client.start()
        self.addCleanup(client.stop)
        self.get = self.client.return_value.get

    def search(self, body="", status=200, url="https://www.google.com/travel/flights"):
        self.get.return_value = SimpleNamespace(text=body, status_code=status, url=url)
        return fetch_results(self.query)

    def check_error(self, kind, retryable=False, **kwargs):
        with self.assertRaises(SearchError) as error:
            self.search(**kwargs)
        self.assertEqual(error.exception.kind, kind)
        self.assertIs(error.exception.retryable, retryable)
        self.assertNotIn("PRIVATE", str(error.exception))

    def test_best_and_other_groups_with_unpriced_results(self):
        rows = self.search(page([[itinerary(470)]], [[itinerary(None), itinerary(520)]]))
        self.assertEqual([f.price for f in rows], [470, None, 520])
        self.assertEqual(rows[0].flights[0].from_airport.code, "SIN")
        self.assertEqual(rows[0].flights[0].to_airport.code, "ICN")
        self.assertEqual(self.get.call_args.kwargs["params"], {"curr": "SGD"})
        self.assertGreater(self.client.call_args.kwargs["timeout"], 0)

    def test_single_group_missing(self):
        for best, other in (([[itinerary(500)]], None), (None, [[itinerary(500)]])):
            with self.subTest(best=bool(best)):
                self.assertEqual(self.search(page(best, other))[0].price, 500)

    def test_only_explicit_empty_group_is_a_no_match(self):
        self.assertEqual(self.search(page([[]], None)), [])
        self.assertEqual(self.search(page(None, [[]])), [])
        self.check_error("incomplete", body=page(None, None))
        self.check_error("incomplete", body=page([None], [None]))
        self.check_error("incomplete", body='<script class="ds:1">data:errorHasStatus: true,ignored</script>')

    def test_unsafe_quotes_are_incomplete(self):
        for price in (None, 0, -1, True, "400"):
            with self.subTest(price=price):
                self.check_error("incomplete", body=page([[itinerary(price)]]))
        self.check_error("incomplete", body=page([[itinerary(300, " ")]]))
        missing = itinerary(300)
        missing[0][2] = []
        self.check_error("incomplete", body=page([[missing]]))

    def test_verification_pages_even_under_http_200(self):
        for body in (
            "<title>Verifying...</title>PRIVATE",
            "<title>Verifying…</title>" + page([[]]),
            '<form id="captcha-form">PRIVATE</form>',
            "Our systems have detected unusual traffic from your computer network.",
        ):
            with self.subTest(body=body[:20]):
                self.check_error("verification", body=body)
        self.check_error("verification", url="https://www.google.com/sorry/index?PRIVATE", status=403)
        self.check_error("verification", url="https://consent.google.com/m?PRIVATE")

    def test_status_and_body_classification(self):
        self.check_error("rate_limit", status=429, body="PRIVATE")
        self.check_error("verification", status=403, body="PRIVATE")
        self.check_error("http", status=503, retryable=True)
        self.check_error("timeout", status=504, retryable=True)
        self.check_error("incomplete", body="")
        self.check_error("parse", body="<p>PRIVATE</p>")
        self.check_error("parse", body='<script class="ds:1">data:PRIVATE,bad</script>')

    def test_network_errors_are_sanitised_and_never_retried_here(self):
        for exc, kind in (
            (TimeoutError("PRIVATE"), "timeout"),
            (primp.TimeoutError("PRIVATE"), "timeout"),
            (OSError("PRIVATE"), "network"),
        ):
            with self.subTest(exc=type(exc)):
                self.get.reset_mock()
                self.get.side_effect = exc
                self.check_error(kind, retryable=True)
                self.get.assert_called_once()

    def test_live_directory_code_applies_only_to_the_flown_airlines(self):
        rows = self.search(page([[itinerary(410)]]))
        self.assertTrue(airline_excluded(config("XY"), "Example Airways", metadata=rows.metadata))
        self.assertFalse(airline_excluded(config("UO"), "Example Airways", metadata=rows.metadata))


def config(*names):
    return {"search": {"exclude_airlines": list(names)}}


class CarrierTests(unittest.TestCase):
    def test_historical_busan_alias_and_codes(self):
        for name in ("HK Express", "Hong Kong Express Airways", "UO"):
            with self.subTest(name=name):
                cfg = config(name)
                self.assertTrue(airline_excluded(cfg, "Cathay Pacific, Hong Kong Express"))
                self.assertTrue(airline_excluded(cfg, "HK-Express"))
                self.assertTrue(airline_excluded(cfg, "UO731"))
                self.assertFalse(airline_excluded(cfg, "Cathay Pacific, Hong Kong Airlines"))

    def test_variants_and_word_boundaries(self):
        cfg = config("T'way Air", "AirAsia", "Scoot", "Peach", "PLAY", "Vietjet")
        for brand in ("T’way Air", "Thai Air Asia", "Scoot", "TR", "Viet-Jet"):
            with self.subTest(brand=brand):
                self.assertTrue(airline_excluded(cfg, brand))
        for other in ("Peachtree", "Scooter Airways", "Playground", "Transit", "Cathay Pacific"):
            with self.subTest(other=other):
                self.assertFalse(airline_excluded(cfg, other))

    def test_rules_follow_config_changes(self):
        cfg = config("HK Express")
        self.assertTrue(airline_excluded(cfg, "Hong Kong Express"))
        cfg["search"]["exclude_airlines"] = ["", "  "]
        self.assertFalse(airline_excluded(cfg, "Hong Kong Express"))
        cfg["search"]["exclude_airlines"] = ["Example-Air"]
        self.assertTrue(airline_excluded(cfg, "Example Air"))


if __name__ == "__main__":
    unittest.main()
