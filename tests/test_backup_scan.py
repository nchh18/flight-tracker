"""Scheduled failover with synthetic responses, a temporary key and no HTTP."""

import base64
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from nacl.public import SealedBox

import backup_scan as b
import tracker
import watch_key
import whentofly as w


class BackupScan(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, GITHUB_ACTIONS="true", GITHUB_EVENT_NAME="schedule",
                         GITHUB_REF="refs/heads/main", GITHUB_REPOSITORY="nchh18/flight-tracker",
                         GITHUB_RUN_ATTEMPT="1", TRACKER_WATCH_SECRET=os.urandom(32).hex())
        env.start()
        self.addCleanup(env.stop)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.cfg = tracker.load_config()
        self.state = {"health": {"issues": {"verification": 1}}}
        self.now = datetime.now(timezone.utc)
        self.dep = self.now.date() + timedelta(days=60)
        self.plan = [("korea", d, "rt", self.dep, self.dep + timedelta(days=7)) for d in ("ICN", "PUS")]
        self.batch = [SimpleNamespace(status="error", issue="verification"), SimpleNamespace(status="skipped")]
        self.save, self.log, self.notify = Mock(), Mock(), Mock(return_value=True)

    def scan(self, effect):
        with patch.object(w, "lookup", side_effect=effect) as self.lookup:
            return b.run(self.cfg, self.root, self.plan, self.batch, self.state, self.notify,
                         self.save, Mock(), self.log)

    def test_only_first_attempt_due_scheduled_main_and_source_errors(self):
        args = SimpleNamespace(force=False, force_digest=False, dry_run=False, no_delay=False, limit=None)
        due = lambda: b.due(self.cfg, args, self.state["health"])
        self.assertTrue(due())
        for k, v in (("GITHUB_RUN_ATTEMPT", "2"), ("GITHUB_EVENT_NAME", "workflow_dispatch"),
                     ("GITHUB_REF", "refs/heads/topic"), ("GITHUB_REPOSITORY", "fork/test")):
            with patch.dict(os.environ, {k: v}):
                self.assertFalse(due())
        for name in vars(args):
            with patch.object(args, name, True):
                self.assertFalse(due())
        for issues in ({}, {"unexpected": 1}, {"no_match": 5}):
            self.state["health"]["issues"] = issues
            self.assertFalse(due())

    def test_no_sender_no_requests(self):
        self.notify = None
        self.assertFalse(self.scan(AssertionError))
        self.lookup.assert_not_called()

    def test_budget_reserved_before_dispatch_including_timeouts_and_reset(self):
        def fail(*_):
            self.assertTrue(self.save.called)
            self.assertEqual(self.state["backup"]["reserved"], 56)
            raise TimeoutError("private request details")

        self.state["backup"] = dict(day=self.now.date().isoformat(), reserved=48)
        self.assertFalse(self.scan(fail))
        self.assertNotIn("private request details", str(self.log.call_args_list))
        self.scan(AssertionError)
        self.lookup.assert_not_called()
        self.assertEqual(self.state["health"]["backup"]["limited"], 1)
        self.state["backup"]["day"] = "2000-01-01"
        self.assertTrue(self.scan([None, None]))
        self.assertEqual(self.state["backup"]["reserved"], 16)

    def test_provider_limits_stop_both_http_200_and_http_429(self):
        def limited(cfg, search, stats):
            stats["limited"] = 1

        for effect in (limited, HTTPError("private", 429, "private", {}, None)):
            self.scan(effect)
            self.assertEqual(self.lookup.call_count, 1)
            self.assertEqual(self.state["health"]["backup"]["limited"], 1)
            self.assertNotIn("private", str(self.log.call_args_list))

    def test_private_opt_in_rotates_without_sending_budget_or_publishing_results(self):
        watch = dict(airports=["HND", "KIX"], start=str(self.dep), end=str(self.dep + timedelta(days=15)),
                     min=5, max=7, party=2, budget=777)
        sealed = SealedBox(watch_key._key().public_key).encrypt(json.dumps(watch).encode())
        path = self.root / "data" / "backup.sealed"
        path.parent.mkdir()
        path.write_bytes(base64.b64encode(sealed))
        for airport in watch["airports"]:
            self.assertTrue(self.scan([None, None]))
            priority, public = (call.args[1] for call in self.lookup.call_args_list)
            self.assertEqual((priority.dest, priority.adults, priority.nights), (airport, 2, (5, 7)))
            self.assertNotIn("budget", priority.params(self.cfg))
            self.assertEqual(public.dest, "ICN")
            self.assertNotIn(airport, json.dumps(self.state))
        path.write_bytes(b"bad blob")
        self.assertFalse(self.scan([None, None]))
        self.assertEqual(self.lookup.call_args.args[1].dest, "PUS")

    def test_failed_notification_is_retryable_and_realert_requires_price_drop(self):
        self.batch[1].status = "no_match"
        self.notify.side_effect = [False, True, True]
        for price, expected in ((500, 1), (500, 2), (499, 2), (475, 3)):
            def deal(cfg, s, stats):
                return w.Quote(s, s.start, s.latest, price, "Sample", self.now, "https://whentofly.io/book/test")
            self.scan(deal)
            self.assertEqual(self.notify.call_count, expected)
            self.assertEqual(self.lookup.call_count, 1)
            if expected == 1:
                self.assertNotIn("thresholds", self.state["backup"])
        saved = json.dumps(self.state)
        self.assertNotIn("whentofly.io", saved)
        self.assertNotIn("Sample", saved)
        self.assertNotIn("ICN|", saved)

    def test_no_repeat_of_an_existing_google_alert(self):
        self.state["alerted"] = {f"ICN|rt|{self.dep}|{self.dep + timedelta(days=7)}": 500}
        def same_price(cfg, s, stats):
            if s.dest == "ICN":
                return w.Quote(s, s.start, s.latest, 500, "Sample", self.now, "https://whentofly.io/book/test")
        self.assertTrue(self.scan(same_price))
        self.notify.assert_not_called()
