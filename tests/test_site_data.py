"""Offline tests of the self-contained page and the Python-to-Node weekly handoff."""

import base64
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import gzip
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import site_data
from tracker import Obs


class SiteDataTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        web = self.root / "web"
        web.mkdir()
        (web / "index.html").write_text("<!--CSS--><!--JS-->", encoding="utf-8")
        for name in ("style.css", "ranking.js", "planner.js", "vault.js", "app.js"):
            (web / name).write_text(f"/* {name} */", encoding="utf-8")
        self.now = datetime(2027, 1, 1, 9, tzinfo=timezone.utc)
        self.today = self.now.date()
        self.fare = Obs(self.now, "de", "FRA", "rt", date(2027, 2, 5), date(2027, 2, 7),
                        800, "A & B", 1)
        self.cfg = {
            "dashboard": {"lookback_days": 7}, "search": {"adults": 1},
            "groups": {"europe": {"one_way_target": 650, "round_trip_target": 1050}},
            "regions": {"de": {"airports": ["FRA", "MUC"], "label": "Germany", "group": "europe"}},
            "_health": {"status": "Degraded", "failed_dates": ["private dates"], "secret": "private token"},
        }

    def render(self, history, visible):
        html = site_data.build(self.root, self.cfg, history, visible, self.now, self.today,
                               {"FRA": "Frankfurt", "MUC": "Munich"})
        data = json.loads(html.split("let DATA = ", 1)[1].split(";\n", 1)[0])
        current = (self.root / "docs" / "current.json").read_text(encoding="utf-8")
        self.assertEqual(data, json.loads(current))
        return html, data

    def test_inline_html_escapes_data_and_matches_public_json(self):
        quote = replace(self.fare, airlines="</sCrIpT><script>alert(1)</script>")
        html, data = self.render([quote], [quote])
        self.assertEqual(html.lower().count("</script>"), 1)
        self.assertEqual(data["fares"][0]["airlines"], quote.airlines)
        self.assertNotIn("private", html)
        self.assertEqual(data["health"], {"status": "Degraded"})
        self.assertIn("failed_dates", self.cfg["_health"])
        self.assertIn("<style>", html)
        self.assertNotIn("<!--", html)
        order = [html.index(x + ".js") for x in ("ranking", "planner", "vault", "app")]
        self.assertEqual(order, sorted(order))
        self.assertEqual(data["regions"]["FRA"], "Germany")
        self.assertEqual(data["groups"]["FRA"], "europe")
        self.assertEqual(data["targets"]["FRA"], [650, 1050])
        self.assertEqual(data["fares"][0]["target"], 1050)
        self.assertIn("2027-02-08", data["holidays"])
        self.assertEqual(data["today"], "2027-01-01")

    def test_backup_exposes_only_counts_and_never_changes_primary_health_or_history(self):
        counts = dict(requests=3, fresh=2, cached=5, filtered=4, errors=1, sent=1, limited=1)
        self.cfg["_health"].update(status="Unhealthy", completed=0, found=0, stopped="verification",
                                   backup={**counts, "price": 599, "book_url": "private link",
                                           "routes": ["private airport"], "raw": {"target": 400}})
        html, data = self.render([], [])
        self.assertNotIn("private", html)
        self.assertEqual(data["health"], {"status": "Unhealthy", "completed": 0, "found": 0,
                                          "stopped": "verification", "backup": counts})
        self.assertEqual(data["fares"], [])
        self.assertEqual(json.loads(gzip.decompress(base64.b64decode(data["archive"]))), [])

    def test_backup_malformed_counts_and_legacy_snapshots(self):
        self.cfg["_health"] = {"backup": {"requests": 0, "errors": 2, "fresh": "private",
                                          "cached": -1, "filtered": ["private"], "sent": True, "limited": 2}}
        html, data = self.render([], [])
        self.assertNotIn("private", html)
        self.assertEqual(data["health"], {"backup": {"requests": 0, "errors": 2}})
        for health in (None, {}, {"backup": {}}, {"backup": "private"}, {"backup": {"sent": 1.2}}):
            with self.subTest(health=health):
                self.cfg["_health"] = health
                self.assertEqual(self.render([], [])[1]["health"], {})

    def test_history_is_complete_while_only_recent_future_offers_appear(self):
        old = replace(self.fare, checked_at=self.now - timedelta(days=500), price=599)
        today = replace(self.fare, depart=self.today)
        ow = replace(self.fare, dest="MUC", trip="ow", ret=None)
        recent = replace(self.fare, checked_at=self.now - timedelta(days=7), price=901)
        self.cfg["_unverified"] = [old, today, ow]
        rows = [old, today, recent, self.fare, ow]
        html, data = self.render(rows, rows)
        self.assertEqual([f["price"] for f in data["fares"]], [800])
        self.assertEqual([f["target"] for f in data["pending"]], [650])
        archive = json.loads(gzip.decompress(base64.b64decode(data["archive"])))
        self.assertEqual(len(archive), len(rows))
        self.assertEqual(archive[-1], [self.now.isoformat(), "MUC", "2027-02-05", "", 800, "A & B", 1])
        self.assertEqual(self.render(rows, rows)[0], html)

    def test_outbound_details_require_the_exact_observation_and_price(self):
        match = {"observed_at": self.now.isoformat(), "price": 800, "duration": 960,
                 "via": ["DOH"], "takeoff": "2027-02-05T02:00"}
        for patch_data, expected in (({}, 960), ({"price": 799}, None),
                                     ({"observed_at": "2027-01-01T08:00:00Z"}, None)):
            with self.subTest(patch_data=patch_data), patch.object(
                    site_data.research, "features", return_value={self.fare.key: {**match, **patch_data}}):
                _, data = self.render([], [self.fare])
                self.assertEqual(data["fares"][0]["duration"], expected)
                self.assertEqual(data["fares"][0]["via"], ["DOH"] if expected else [])

    @unittest.skipUnless(shutil.which("node"), "Node needed to run the optional weekly digest")
    def test_weekly_integration_returns_original_observation_and_holiday_adjusted_leave(self):
        repo = Path(__file__).resolve().parents[1]
        for path in ("web/ranking.js", "weekly_top.js"):
            shutil.copyfile(repo / path, self.root / path)
        history = [replace(self.fare, depart=self.fare.depart + timedelta(days=i),
                           ret=self.fare.ret + timedelta(days=i), price=900 + i,
                           checked_at=self.now - timedelta(days=1)) for i in range(1, 16)]
        visible = [replace(self.fare, trip="ow", ret=None), self.fare]
        result = site_data.weekly(self.root, self.cfg, history, visible, self.now, self.today)
        self.assertEqual(len(result), 1)
        item, score, percentile, leave = result[0]
        self.assertIs(item, self.fare)
        self.assertGreater(score, 0)
        self.assertEqual(percentile, 0)
        self.assertEqual(leave, 1)  # Friday, weekend, Monday observed holiday
        self.cfg["_unverified"] = [self.fare]
        self.assertEqual(site_data.weekly(self.root, self.cfg, history, visible, self.now, self.today), [])

    def test_optional_weekly_failures_do_not_interrupt_the_digest(self):
        for error in (FileNotFoundError(), subprocess.TimeoutExpired("node", 20)):
            with patch("site_data.subprocess.run", side_effect=error):
                result = site_data.weekly(self.root, self.cfg, [], [self.fare], self.now, self.today)
                self.assertEqual(result, [])
