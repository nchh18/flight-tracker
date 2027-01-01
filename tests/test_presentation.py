"""Offline tests of the dashboards, digest and individual fare alerts."""

import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

import tracker as t


class PresentationTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2027, 1, 1, 7, 5, tzinfo=timezone.utc)
        self.today = self.now.astimezone(t.SGT).date()
        seen = datetime(2026, 12, 31, 17, 31, tzinfo=timezone.utc)
        self.ow = t.Obs(seen, "italy", "FCO", "ow", date(2027, 5, 1), None, 503, "Gulf Air", 1)
        self.rt = t.Obs(seen, "italy", "FCO", "rt", date(2027, 12, 27), date(2028, 1, 3),
                        910, "A & B", 0)
        self.cfg = {
            "search": {"origin": "SIN"},
            "alerts": {},
            "regions": {"italy": {"label": "Italy", "airports": ["FCO"], "trips": ["one-way", "return"]}},
        }
        # Exercise formatting without depending on a particular search adapter or network.
        for name, value in (("build_query", None), ("flights_url", "https://example.org/search")):
            mock = patch.object(t, name, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def dashboards(self, history):
        data = t.dashboard_data(self.cfg, history, self.now, self.today)
        return [render(self.cfg, data, self.now, self.today, {}) for render in (t.render_html, t.render_md)]

    def test_only_one_way_fare_is_in_index(self):
        page, md = self.dashboards([self.ow])
        for index in (page.split("</nav>")[0], md.split("## Italy")[0]):
            self.assertIn("S$503", index)
            self.assertIn("one-way", index)
            self.assertIn("Coverage unknown", index)
        for rendered in (page, md):
            self.assertIn("01 Jan 2027 01:31 SGT", rendered)
            self.assertNotIn(" ago", rendered)

    def test_round_trip_disclosure_and_years(self):
        deal = t.Deal(self.rt, ["under target"], 0.8)
        messages = [t.format_deals(self.cfg, [deal], self.today),
                    t.format_digest(self.cfg, [self.rt], self.now, self.today, {}, "Scan summary")]
        for rendered in messages + self.dashboards([self.rt]):
            self.assertIn("Outbound A &amp; B, direct", rendered)
            self.assertIn("return unverified", rendered)
            self.assertIn("Dec 2027", rendered)
            self.assertIn("Jan 2028", rendered)

    def test_failed_rechecks_do_not_look_like_live_fares(self):
        self.cfg["_unverified"] = [self.ow]
        self.cfg["_health"] = {
            "status": "Unhealthy", "planned": 50, "attempted": 6, "completed": 0,
            "found": 0, "errors": 6, "issues": {"network_error": 6}, "skipped": 44,
            "last_attempt": self.now.isoformat(), "last_fare": self.ow.checked_at.isoformat(),
        }
        for rendered in self.dashboards([]):
            for text in ("Unhealthy", "6 attempted", "0 answered", "0 fares", "44 skipped",
                         "network error", "Last healthy scan unknown", "01 Jan 2027 15:05 SGT",
                         "Failed rechecks", "last seen at S$503"):
                self.assertIn(text, rendered)
            self.assertEqual(rendered.count("S$503"), 1)
            self.assertNotIn("https://example.org/search", rendered)
        digest = t.format_digest(self.cfg, [], self.now, self.today, {}, "Scan summary")
        self.assertNotIn("S$503", digest)
        self.assertIn("Unhealthy", digest)


if __name__ == "__main__":
    unittest.main()
