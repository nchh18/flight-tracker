"""Offline tests. Every key and encrypted archive lives only for one test."""

import base64
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from checks import Check
import private_trips as watches
import research
from tracker import Obs


NOW = datetime(2027, 1, 1, 1, tzinfo=timezone.utc)
TODAY = NOW.date()


def secret():
    return base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")


class PrivateWatches(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "docs" / "watches.bin"
        self.trip = dict(name="Synthetic & Test", start="2027-01-15", end="2027-01-18",
                         min=5, max=7, airports=["AAA", "BBB"], openJaw=True,
                         maxStops=-1, party=2, budget=100, bags=1, airline="Example")
        self.config = dict(key=secret(), trips=[self.trip], prefs={"homeLag": 1})
        env = patch.dict(os.environ, {"TRACKER_TRIPS": ""})
        env.start()
        self.addCleanup(env.stop)

    def load(self):
        os.environ["TRACKER_TRIPS"] = json.dumps(self.config)
        return watches.load(self.root)

    def record(self, price, notify, hour=0):
        context = self.load()
        now = NOW + timedelta(hours=hour)
        item = watches.plan(context, TODAY, 1, 60)[0]
        obs = Obs(now, *item, price, "Example", 1)
        check = Check(now.isoformat(), obs.dest, obs.trip, str(obs.depart), str(obs.ret), "priced")
        research_row = research.capture({"search": {"origin": "SIN"}}, obs.dest,
                                        obs.depart, obs.ret, [], [], None, now)
        watches.finish(context, self.root, [obs], [check], now, notify, [research_row])
        return item

    def test_no_secret_and_invalid_inputs(self):
        self.assertIsNone(watches.load(self.root))
        self.assertEqual(watches.plan(None, TODAY, 2, 365), [])
        self.trip["start"] = "invalid-date"
        with self.assertRaises(ValueError) as error:
            self.load()
        self.assertNotIn(self.trip["start"], str(error.exception))
        self.assertFalse(self.path.exists())

    def test_deadline_home_lag_blocked_and_horizon(self):
        self.trip["returnBy"] = "2027-01-22"
        self.config["prefs"].update(blocked=[dict(start="2027-01-23")], buffer=1)
        self.assertEqual(watches.plan(self.load(), TODAY, 8, 18), [])
        plan = watches.plan(self.load(), TODAY, 12, 60)
        self.assertEqual(len(plan), 4)
        self.assertEqual({r[1] for r in plan}, {"AAA", "BBB", "AAA-BBB", "BBB-AAA"})
        self.assertTrue(all(r[4] == date(2027, 1, 20) for r in plan))
        self.trip["returnBy"] = "2027-01-20"
        self.assertFalse(watches.plan(self.load(), TODAY, 1, 60))

    def test_settings_and_round_robin(self):
        self.config["trips"].append(dict(self.trip, airports=["CCC"], party=1, maxStops=0))
        ctx = self.load()
        plan = watches.plan(ctx, TODAY, 2, 60)
        self.assertEqual([item[1] for item in plan], ["AAA", "CCC"])
        self.assertEqual(watches.settings(ctx, plan[0]), dict(airline="Example", adults=2,
                                                              checked_bags=1, max_stops=None))
        self.assertEqual(watches.settings(ctx, plan[1])["max_stops"], 0)

    def test_authenticated_ciphertext_and_failed_load_do_not_overwrite(self):
        self.record(250, None)
        raw = self.path.read_bytes()
        self.assertNotIn(self.trip["name"].encode(), raw)
        self.assertNotIn(self.config["key"].encode(), raw)
        self.assertEqual(self.load()["state"]["history"][0]["price"], 250)
        self.assertEqual(len(self.load()["state"]["research"]), 1)
        key = self.config["key"]
        self.config["key"] = secret()
        with self.assertRaises(ValueError):
            self.load()
        self.assertEqual(self.path.read_bytes(), raw)
        self.config["key"] = key
        self.path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        with self.assertRaises(ValueError):
            self.load()

    def test_recheck_then_rotate_and_alert_on_target_or_new_low(self):
        send = Mock(return_value=True)
        a = self.record(260, send)
        send.assert_not_called()
        self.assertEqual(self.record(220, send, 8), a)
        self.assertIn("New low", send.call_args.args[0])
        self.assertNotEqual(self.record(195, send, 16), a)
        self.assertIn("Target reached", send.call_args.args[0])
        self.assertIn("Synthetic &amp; Test", send.call_args.args[0])
        self.record(195, send, 24)
        self.assertEqual(send.call_count, 2)

    def test_unsent_target_retries(self):
        send = Mock(side_effect=[False, True])
        self.record(200, send)
        self.record(200, send, 8)
        self.record(200, send, 16)
        self.assertEqual(send.call_count, 2)

    def test_budget_edits_and_reordering_keep_history_but_new_search_does_not_inherit_it(self):
        self.record(230, None)
        self.trip.update(name="Renamed", budget=120)
        self.config["trips"].insert(0, dict(self.trip, airports=["CCC"]))
        self.assertEqual(self.load()["state"]["history"][0]["watch"], 1)
        self.trip["party"] = 3
        self.assertEqual(self.load()["state"]["history"], [])
