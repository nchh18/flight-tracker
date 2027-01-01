"""Offline examples using the provider's installed result classes."""

from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fast_flights.model import Airport, CarbonEmission, Flights, SimpleDatetime, SingleFlight
from fast_flights.parser import ResultList

import research


NOW = datetime(2027, 3, 31, 17, tzinfo=timezone.utc)  # April 1 in Singapore
OUT = date(2027, 4, 2)
BACK = date(2027, 4, 9)
CFG = {
    "search": {"origin": "SIN", "exclude_airlines": ["ABC"], "max_stops": 1},
    "alerts": {"token": "PRIVATE", "chat_id": "PRIVATE"},
}


def leg(a, b, start, end, duration):
    return SingleFlight(Airport(a, a), Airport(b, b), SimpleDatetime((2027, 4, 2), start),
                        SimpleDatetime((2027, 4, 2), end), duration, "Test aircraft")


def fare(price, nonstop=False):
    segments = [leg("SIN", "ICN", (10, 0), (17, 30), 390)] if nonstop else [
        leg("SIN", "HKG", (10, 0), (14, 0), 240),
        leg("HKG", "ICN", (15, 30), (20, 0), 210),
    ]
    return Flights("test", price, ["Example Air"], segments, CarbonEmission(200, 100))


def sample(stamp=NOW, price=430, ret=BACK, return_from=None):
    best = fare(price)
    return research.capture(CFG, "ICN", OUT, ret, ResultList([best]), [best], best,
                            stamp, return_from)


class ResearchTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "data" / "research"

    def test_priced_population_and_capped_options(self):
        eligible = [fare(440), fare(430), fare(430), fare(550, True), fare(490), fare(525, True)]
        results = ResultList(eligible + [fare(0), fare(None), fare(150)])
        row = research.capture(CFG, "ICN", OUT, BACK, results, eligible, eligible[1], NOW)
        self.assertNotIn("PRIVATE", json.dumps(row, allow_nan=False))
        self.assertEqual((row["results"], row["priced"], row["eligible"]), (9, 7, 6))
        self.assertEqual((row["min"], row["median"], row["max"]), (430, 465, 550))
        self.assertEqual(row["nonstop_min"], 525)
        self.assertEqual([o["price"] for o in row["options"]], [430, 525, 440])
        self.assertEqual(row["segments_scope"], "outbound")
        self.assertEqual((row["days_ahead"], row["nights"]), (1, 7))
        self.assertEqual(row["options"][0]["duration"], 540)  # local clocks differ by 1h
        self.assertEqual(row["options"][0]["connection_minutes"], 90)
        self.assertEqual(row["options"][1]["duration"], 390)
        self.assertEqual(row["options"][0]["segments"][1]["duration"], 210)
        self.assertEqual(row["max_stops"], 1)
        self.assertTrue(row["hide_self_transfer"])

    def test_missing_optional_details_and_dst_ambiguity(self):
        item = fare(500)
        item.flights[0].departure = None
        item.flights[1].duration = None
        item.flights[1].arrival = SimpleDatetime((2027, 2, 30), (11, 0))
        row = research.capture(CFG, "ICN", OUT, BACK, [item], [item], item, NOW)
        self.assertIsNone(row["options"][0]["duration"])
        self.assertIsNone(row["options"][0]["segments"][1]["arrival"])
        self.assertIsNone(research._utc("2027-10-31T02:30", "FRA"))
        self.assertIsNone(research._utc("2027-03-28T02:30", "FRA"))
        self.assertIsNone(research._utc("2027-03-28T10:30", "ZZZ"))

    def test_features_preserve_observation_time_dates_and_joins(self):
        previous = sample(NOW - timedelta(days=1), 400)
        records = [sample(), previous, sample(ret=None), sample(return_from="NRT")]
        research.archive(self.root, records, NOW)
        research.archive(self.root, [sample()], NOW)
        saved = (self.folder / "2027-03.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(saved), 4)
        rows = research.features(self.root, NOW)
        self.assertIn("ICN|ow|2027-04-02|", rows)
        self.assertIn("ICN-NRT|rt|2027-04-02|2027-04-09", rows)
        chosen = rows["ICN|rt|2027-04-02|2027-04-09"]
        self.assertEqual((chosen["observed_at"], chosen["price"]), (NOW.isoformat(), 430))
        self.assertEqual((chosen["duration"], chosen["via"]), (540, ["HKG"]))
        self.assertEqual(chosen["takeoff"], "2027-04-02T10:00")
        self.assertEqual(chosen["landing"], "2027-04-02T20:00")
        self.assertEqual(list(research.features(self.root, NOW - timedelta(hours=1))
                              .values())[0]["price"], 400)

    def test_empty_and_filtered_rechecks_retire_old_features(self):
        for results, status in (([], "no_match"), ([fare(250)], "filtered")):
            row = research.capture(CFG, "ICN", OUT, BACK, results, [], None, NOW)
            self.assertEqual(row["status"], status)
            self.assertIsNone(row["min"])
            self.assertFalse(row["options"])
            research.archive(self.root, [sample(NOW - timedelta(hours=2)), row], NOW)
            self.assertEqual(research.features(self.root, NOW), {})

    def test_rolling_calendar_retention_even_on_empty_run(self):
        now = datetime(2028, 2, 29, 18, tzinfo=timezone.utc)
        first = research.cutoff(now)
        self.assertEqual(first, datetime(2026, 2, 28, 18, tzinfo=timezone.utc))
        rows = [sample(first - timedelta(days=32)), sample(first - timedelta(seconds=1)),
                sample(first), sample(now)]
        research.archive(self.root, rows, first)
        research.archive(self.root, [], now)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()),
                         ["2026-02.jsonl", "2028-02.jsonl"])
        self.assertEqual(json.loads((self.folder / "2026-02.jsonl").read_text()), sample(first))

    def test_failed_write_leaves_original_archive_untouched(self):
        research.archive(self.root, [sample()], NOW)
        path = self.folder / "2027-03.jsonl"
        before = path.read_bytes()
        with self.assertRaises(TypeError):
            research.archive(self.root, [dict(sample(), options=object())], NOW)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(self.folder.iterdir()), [path])
