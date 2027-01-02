"""Isolated scheduled-run and encrypted-watch integration tests, with no live requests."""

import base64
from contextlib import ExitStack, redirect_stdout
from datetime import date, datetime, timezone
from functools import partial
import gzip
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import private_trips
import tracker as t
import watch_key


NOW = datetime(2027, 1, 1, 3, tzinfo=timezone.utc)
NAME = "Confidential test watch"
CARRIER = "Confidential test carrier"
DEPART = "2027-07-19"


def random_key():
    return base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")


def offer(carrier, price):
    return [SimpleNamespace(price=price, airlines=[carrier], flights=[SimpleNamespace()])]


class EncryptedRunTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        self.output = stack.enter_context(redirect_stdout(io.StringIO()))
        stack.enter_context(patch.dict(os.environ, TRACKER_WATCH_SECRET=random_key(),
                                       TRACKER_TRIPS="", TELEGRAM_BOT_TOKEN="",
                                       TELEGRAM_CHAT_ID="", GITHUB_ACTIONS="true"))
        self.data, self.docs = self.root / "data", self.root / "docs"
        web = self.root / "web"
        web.mkdir()
        for name in ("index.html", "style.css", "planner.js", "ranking.js", "vault.js", "app.js"):
            (web / name).write_text("<!--JS-->" if name == "index.html" else "", encoding="utf-8")
        paths = dict(ROOT=self.root, DATA_DIR=self.data, DOCS_DIR=self.docs,
                     LOG_PATH=self.data / "tracker.log", LOCK_PATH=self.data / ".lock",
                     STATE_PATH=self.data / "state.json", CHECKS_PATH=self.data / "checks.csv",
                     PRICES_PATH=self.data / "prices.csv", SECRETS_PATH=self.root / "secrets.toml",
                     DASHBOARD_HTML=self.docs / "index.html", DASHBOARD_MD=self.root / "DASHBOARD.md")
        # Function defaults capture the original paths at import time.
        for name in ("load_state", "save_state", "load_history", "save_history"):
            path = paths["STATE_PATH" if name.endswith("state") else "PRICES_PATH"]
            stack.enter_context(patch.object(t, name, partial(getattr(t, name), path=path)))
        stack.enter_context(patch.multiple(t, **paths))
        self.fetch = stack.enter_context(patch.object(t, "fetch_results"))
        self.telegram = stack.enter_context(patch.object(t, "telegram_api", return_value={}))
        self.config = {"key": random_key(), "trips": [
            dict(name=NAME, airports=["YVR", "BOS"], start=DEPART, end=DEPART, min=7, max=7,
                 party=2, budget=1000, maxStops=1, bags=1, openJaw=True)
        ], "prefs": {"homeLag": 1}}
        watch_key.provision(self.root)
        watch_key.seal(self.root, self.config)

    def assert_private(self):
        text = self.output.getvalue()
        for path in self.root.rglob("*"):
            if path.is_file() and path.suffix != ".bin":
                text += path.read_text(encoding="utf-8")
        current = self.docs / "current.json"
        if current.exists():
            encoded = json.loads(current.read_text(encoding="utf-8"))["archive"]
            text += gzip.decompress(base64.b64decode(encoded)).decode()
        for value in (NAME, CARRIER, DEPART, self.config["key"], os.environ["TRACKER_WATCH_SECRET"]):
            if value in text:
                self.fail("A private watch field escaped into a public output.")

    def scan(self, *private_offers):
        plan = [("korea", "ICN", "rt", date(2027, 4, i), date(2027, 4, i + 7))
                for i in range(1, 7)]
        self.fetch.side_effect = list(private_offers) + [offer("Example Air", 750)] * 4
        args = SimpleNamespace(force=True, force_digest=False, limit=6, no_delay=True, dry_run=False)
        with patch.object(t, "choose_batch", return_value=plan):
            return t._run(args, NOW)

    def test_initialize_only_and_reopen_with_runner_secret(self):
        with patch.object(sys, "argv", ["tracker.py", "--initialize-watches"]):
            self.assertEqual(t.main(), 0)
        self.fetch.assert_not_called()
        self.telegram.assert_not_called()
        self.assertFalse((self.data / "prices.csv").exists())
        os.environ.pop("TRACKER_TRIPS", None)
        watch_key.configure(self.root)
        context = private_trips.load(self.root)
        self.assertEqual(context["state"]["trips"], self.config["trips"])
        self.assertEqual(context["state"]["history"], [])
        self.assert_private()

    def test_provider_success_separates_quotes_checks_history_and_dashboard(self):
        self.assertEqual(self.scan(offer(CARRIER, 1750), offer(CARRIER, 1690)), 0)
        self.assertEqual(self.fetch.call_count, 6)
        self.telegram.assert_not_called()
        state = private_trips.load(self.root)["state"]
        self.assertEqual([row["dest"] for row in state["history"]], ["YVR", "YVR-BOS"])
        self.assertEqual(len(state["checks"]), 2)
        multi = state["research"][1]
        self.assertEqual((multi["dest"], multi["return_from"], multi["adults"], multi["checked_bags"]),
                         ("YVR", "BOS", 2, 1))
        self.assertEqual(len(t.load_history()), 4)
        self.assertEqual(len(t.read_checks(t.CHECKS_PATH)), 4)
        archive = self.data / "research" / "2027-01.jsonl"
        self.assertEqual(len(archive.read_text(encoding="utf-8").splitlines()), 4)
        self.assert_private()

    def test_blocked_private_search_stops_whole_batch_and_redacts_failure_details(self):
        self.assertEqual(self.scan(t.SearchError("verification", CARRIER)), 1)
        self.assertEqual(self.fetch.call_count, 1)
        checks = private_trips.load(self.root)["state"]["checks"]
        self.assertEqual([r["status"] for r in checks], ["error", "skipped"])
        self.assertEqual(t.load_state()["health"]["failed_dates"], [])
        self.assert_private()

    def test_backup_cannot_turn_a_verification_stop_into_a_healthy_scan(self):
        import whentofly

        def lookup(cfg, s, counts):
            self.assertEqual((s.dest, s.adults, s.target), ("ICN", 1, 600))
            counts["fresh"] += 1
            return whentofly.Quote(s, s.start, s.latest, 321, CARRIER, NOW,
                                   "https://whentofly.io/book/sample")

        env = dict(GITHUB_EVENT_NAME="schedule", GITHUB_REPOSITORY="nchh18/flight-tracker",
                   GITHUB_REF="refs/heads/main", GITHUB_RUN_ATTEMPT="1",
                   TELEGRAM_BOT_TOKEN=random_key(), TELEGRAM_CHAT_ID="fake")
        args = SimpleNamespace(force=False, dry_run=False, limit=None, force_digest=False, no_delay=False)
        plan = [("korea", "ICN", "rt", date(2027, 4, i), date(2027, 4, i + 7))
                for i in range(1, 7)]
        self.fetch.side_effect = t.SearchError("verification", CARRIER)
        with patch.dict(os.environ, **env), patch.object(t, "choose_batch", return_value=plan), \
                patch.object(t.time, "sleep"), patch.object(whentofly, "lookup", side_effect=lookup):
            self.assertEqual(t._run(args, NOW), 1)
            self.assertEqual(t._run(args, NOW), 0)  # nothing due
        self.assertEqual(self.fetch.call_count, 1)
        state = t.load_state()
        h = state["health"]
        self.assertEqual((h["planned"], h["attempted"], h["completed"], h["found"],
                          h["skipped"], h["stopped"], h["last_fare"]), (6, 1, 0, 0, 5, "verification", None))
        self.assertEqual((h["backup"]["fresh"], h["backup"]["sent"]), (2, 2))
        self.assertEqual(t.scan_cap(t.load_config()["schedule"], state["volume"]), 6)
        self.assertEqual(t.load_history(), [])
        self.assertEqual(state["alerted"], {})
        self.assertEqual(state["backup"]["reserved"], 16)
        self.assertEqual(self.telegram.call_count, 3)  # two backup alerts and Google warning
        self.assertNotIn("whentofly.io/book", self.output.getvalue())
        self.assert_private()

    def test_wrong_runner_secret_fails_closed(self):
        os.environ["TRACKER_WATCH_SECRET"] = random_key()
        with self.assertRaises(ValueError):
            watch_key.configure(self.root)
        self.assertFalse(os.getenv("TRACKER_TRIPS"))
        self.assert_private()
