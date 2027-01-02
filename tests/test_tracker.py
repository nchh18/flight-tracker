"""End-to-end regression checks. No live requests, credentials or real data writes."""

import random
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import tracker as t
from checks import Check, adjust_volume, current_quotes, read_checks, scan_cap, summarize

NOW = datetime(2027, 1, 1, 7, tzinfo=timezone.utc)
TODAY = NOW.date()
PHUKET = ("thailand", "HKT", "rt", date(2027, 4, 2), date(2027, 4, 9))
ROME = ("italy", "FCO", "ow", date(2027, 5, 1), None)
SEOUL = ("korea", "ICN", "rt", date(2027, 4, 2), date(2027, 4, 9))
QUOTE = (465, "Shandong", 1)


def observation(item=PHUKET, price=276, carrier="Thai"):
    return t.Obs(NOW - timedelta(days=1), *item, price, carrier, 1)


def args(dry=False):
    return SimpleNamespace(force=True, force_digest=True, limit=0, no_delay=True, dry_run=dry)


class TrackingTests(unittest.TestCase):
    def setUp(self):
        self.cfg = t.load_config()
        log = patch.object(t, "log")
        self.log = log.start()
        self.addCleanup(log.stop)
        # Unit tests must never touch live archives, encrypted trips or real settings.
        for target in (patch.object(t, "open_watches", return_value=None),
                       patch.object(t.research, "archive")):
            target.start()
            self.addCleanup(target.stop)

    def collect(self, items, results):
        self.fn = Mock(side_effect=results)
        self.sleep = Mock()
        return t.run_searches(self.cfg, items, NOW, self.fn, self.sleep)

    def test_phuket_no_match_removed_from_digest_and_dashboard(self):
        for result in (None, t.FILTERED):
            old = observation()
            _, batch, _ = self.collect([PHUKET], [result])
            visible = t.visible_history(self.cfg, [old], batch, NOW, TODAY)
            self.assertEqual(visible, [])
            self.assertEqual(self.cfg["_unverified"], [])
            digest = t.format_digest(self.cfg, visible, NOW, TODAY, {}, "ok")
            md = t.render_md(self.cfg, t.dashboard_data(self.cfg, visible, NOW, TODAY), NOW, TODAY, {})
            self.assertNotIn("S$276", digest + md)
            self.assertEqual(old.price, 276)

    def test_error_skips_and_recovery_do_not_resurrect_withdrawn_quote(self):
        old = observation()
        _, batch, why = self.collect([PHUKET, ROME], [t.SearchError("verification")])
        self.assertEqual(why, "verification")
        self.assertEqual(self.fn.call_count, 1)
        self.assertEqual([c.status for c in batch], ["error", "skipped"])
        self.assertEqual(current_quotes([old], batch), ([], [old]))
        self.assertEqual(current_quotes([observation(ROME)], batch)[0], [observation(ROME)])
        no = Check((NOW - timedelta(hours=1)).isoformat(), "HKT", "rt", "2027-04-02", "2027-04-09", "no_match")
        self.assertEqual(current_quotes([old], [no] + batch), ([], []))
        new = t.Obs(NOW + timedelta(hours=1), *PHUKET, 260, "Thai", 0)
        self.assertEqual(current_quotes([old, new], [no] + batch), ([new], []))

    def test_busan_historical_alert_only_removes_ineligible_threshold(self):
        old = observation(("korea", "PUS", "rt", date(2027, 5, 26), date(2027, 6, 2)),
                          599, "Cathay Pacific, Hong Kong Express")
        other = observation(ROME, 503, "Gulf Air")
        state = {"alerted": {old.key: 599, other.key: 503}}
        raw = [old, other]
        self.assertEqual(t.prepare_history(self.cfg, raw, state), ([other], 1))
        self.assertEqual(state["alerted"], {other.key: 503})
        self.assertEqual(len(raw), 2)
        self.assertEqual(t.visible_history(self.cfg, raw, [], NOW, TODAY), [other])

    def test_unpriced_and_filtered_choices_never_win(self):
        def fare(price, name):
            return SimpleNamespace(price=price, airlines=[name], flights=[1, 2])
        with patch.object(t, "fetch_results", return_value=[fare(None, "A"), fare(130, "UO"), fare(465, "Shandong")]):
            self.assertEqual(t.search_cheapest(self.cfg, "ICN", *SEOUL[3:]), QUOTE)
        with patch.object(t, "fetch_results", return_value=[fare(599, "Hong Kong Express")]):
            self.assertIs(t.search_cheapest(self.cfg, "PUS", *SEOUL[3:]), t.FILTERED)

    def test_bounded_transient_retry(self):
        found, batch, stopped = self.collect([SEOUL], [t.SearchError("timeout"), QUOTE])
        self.sleep.assert_called_once_with(5)
        self.assertEqual((len(found), batch[0].attempts, stopped), (1, 2, ""))
        _, batch, _ = self.collect([SEOUL], [t.SearchError("network")] * 3)
        self.assertEqual((self.fn.call_count, batch[0].status), (2, "error"))

    def test_manual_links_cover_actual_failures_only(self):
        _, batch, stopped = self.collect([SEOUL, PHUKET, ROME], [QUOTE, t.SearchError("verification")])
        self.cfg["_health"] = summarize(batch, stopped, NOW, {})
        links = list(t.manual_checks(self.cfg, TODAY))
        self.assertEqual(len(links), 1)
        label, url = links[0]
        self.assertIn("Phuket", label)
        self.assertIn("09 Apr 2027", label)
        self.assertTrue(url.startswith("https://www.google.com/travel/flights/search?"))
        self.assertIn("curr=SGD", url)
        self.assertEqual(list(t.manual_checks(self.cfg, date(2027, 4, 3))), [])

    def test_repeated_errors_record_all_skips_and_preserve_success_time(self):
        found, batch, reason = self.collect([SEOUL] * 12, [QUOTE] + [t.SearchError("parse")] * 6)
        self.assertEqual((len(found), self.fn.call_count), (1, 7))
        prev = {"last_success": "2026-12-01T04:00:00+00:00"}
        h = summarize(batch, reason, NOW, prev)
        self.assertEqual((h["found"], h["errors"], h["skipped"], h["status"]), (1, 6, 5, "Unhealthy"))
        self.assertEqual(h["last_success"], prev["last_success"])
        self.assertEqual(h["last_fare"], NOW.isoformat())

    def test_health_boundaries(self):
        for success, status in ((9, "Healthy"), (7, "Degraded"), (6, "Unhealthy")):
            _, batch, reason = self.collect([SEOUL] * 10, [QUOTE] * success + [t.SearchError("parse")] * (10-success))
            self.assertEqual(summarize(batch, reason, NOW, {})["status"], status)
        _, empty, _ = self.collect([SEOUL] * 10, [None] * 10)
        self.assertEqual(summarize(empty, "", NOW, {})["status"], "Unhealthy")

    def test_volume_and_rotation(self):
        state = {}
        schedule = self.cfg["schedule"]
        for size in schedule["scan_sizes"]:
            for _ in range(2):
                self.assertEqual(scan_cap(schedule, state), size)
                adjust_volume(schedule, state, {"status": "Healthy", "stopped": ""})
        adjust_volume(schedule, state, {"status": "Unhealthy", "stopped": "verification"})
        self.assertEqual(scan_cap(schedule, state), schedule["scan_sizes"][0])
        plan = t.plan_searches(self.cfg, [], {}, NOW, TODAY, random.Random(123))
        self.assertEqual(len(plan), 179)
        self.assertTrue(all((r[4] or r[3]) <= TODAY + timedelta(days=365) for r in plan))
        first = t.choose_batch(plan, [], [], 6)
        _, checks, _ = self.collect(first, [None] * 6)
        second = t.choose_batch(plan, [], checks, 6)
        self.assertEqual(len({r[1:3] for r in first + second}), 12)

    def test_integrated_partial_run_and_healthy_recovery(self):
        raw = [observation(), observation(ROME, 503, "Gulf Air")]
        state = {}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "checks.csv"
            with (patch.object(t, "CHECKS_PATH", path),
                  patch.object(t, "load_state", return_value=state),
                  patch.object(t, "load_history", return_value=raw),
                  patch.object(t, "save_history") as save,
                  patch.object(t, "save_state"),
                  patch.object(t, "send_message", return_value=True) as send,
                  patch.object(t, "write_dashboards") as render,
                  patch.object(t, "choose_batch", return_value=[PHUKET, SEOUL, ROME]),
                  patch.object(t, "search_cheapest", side_effect=[None, QUOTE, t.SearchError("rate_limit")]) as search):
                self.assertEqual(t._run(args(), NOW), 1)
                self.assertEqual([x.status for x in read_checks(path)], ["no_match", "priced", "error"])
                self.assertEqual(state["health"]["status"], "Unhealthy")
                self.assertEqual(state["last_warning"], TODAY.isoformat())
                self.assertNotIn("last_digest", state)
                self.assertEqual(len(save.call_args.args[0]), 3)
                self.assertEqual([o.price for o in render.call_args.args[1]], [465])
                self.assertEqual(send.call_count, 2)
                self.assertIn("Partial scan", send.call_args.args[0])
                self.assertNotIn("S$503", send.call_args.args[0])
                send.reset_mock()
                search.side_effect = [None, QUOTE, (503, "Gulf Air", 1)]
                self.assertEqual(t._run(args(), NOW + timedelta(hours=2)), 0)
                self.assertEqual(state["health"]["status"], "Healthy")
                self.assertEqual(len(read_checks(path)), 6)
                self.assertEqual(send.call_count, 2)  # Rome and digest, Seoul already alerted
                self.assertNotIn("S$276", send.call_args.args[0])
                self.assertEqual(state["last_digest"], TODAY.isoformat())

    def test_dry_run_cannot_write_or_send(self):
        with (patch.object(t, "load_state", return_value={}),
              patch.object(t, "load_history", return_value=[]),
              patch.object(t, "read_checks", return_value=[]),
              patch.object(t, "choose_batch", return_value=[SEOUL]),
              patch.object(t, "search_cheapest", return_value=QUOTE),
              patch.object(t, "telegram_api") as telegram,
              patch.object(t, "save_checks") as checks,
              patch.object(t, "save_history") as history,
              patch.object(t, "save_state") as state,
              patch.object(t, "write_dashboards") as dashboard):
            self.assertEqual(t._run(args(dry=True), NOW), 0)
            for mock in (telegram, checks, history, state, dashboard):
                mock.assert_not_called()

    def test_schedule_inside_gap_distinguishes_paused_digest_from_digest_only(self):
        scheduled = args()
        scheduled.force = scheduled.force_digest = False
        last = (NOW - timedelta(hours=2)).isoformat()
        state = {"last_run": last, "health": {"last_attempt": last, "status": "Unhealthy",
                                               "stopped": "verification"}}
        with (patch.object(t, "load_state", return_value=state),
              patch.object(t, "load_history", return_value=[observation()]),
              patch.object(t, "read_checks", return_value=[]),
              patch.object(t, "save_state") as save,
              patch.object(t, "run_searches") as scan,
              patch.object(t, "send_message", return_value=True) as send,
              patch("builtins.print") as output):
            self.assertEqual(t._run(scheduled, NOW), 0)
            self.assertIn("Nothing due yet", output.call_args.args[0])
            save.assert_not_called()
            send.assert_not_called()
            self.assertNotIn("last_digest", state)

            state["health"].update(status="Healthy", stopped="")
            self.assertEqual(t._run(scheduled, NOW), 0)
            self.assertIn("Digest only", output.call_args.args[0])
            send.assert_called_once()
            save.assert_called_once()
            self.assertEqual(state["last_digest"], TODAY.isoformat())
            self.assertEqual(state["last_run"], last)
            scan.assert_not_called()

    def test_digest_state_waits_for_positive_telegram_acknowledgement(self):
        scheduled = args()
        scheduled.force = scheduled.force_digest = False
        last = (NOW - timedelta(hours=2)).isoformat()
        state = {"last_run": last, "health": {"last_attempt": last, "status": "Healthy"}}
        with (patch.object(t, "load_state", return_value=state),
              patch.object(t, "load_history", return_value=[observation()]),
              patch.object(t, "read_checks", return_value=[]),
              patch.object(t, "save_state"),
              patch.object(t, "run_searches") as scan,
              patch.object(t, "get_secret", return_value="dummy"),
              patch.object(t.urllib.request, "urlopen") as request,
              patch("builtins.print")):
            response = request.return_value.__enter__.return_value
            for body in (b'{"ok":false,"description":"private error"}', b'{}', b'null'):
                response.read.return_value = body
                self.assertEqual(t._run(scheduled, NOW), 1)
                self.assertNotIn("last_digest", state)
                self.assertIn("Could not send Telegram", self.log.call_args.args[0])
                self.assertNotIn("private error", str(self.log.mock_calls))
            response.read.return_value = b'{"ok":true,"result":{"message_id":42}}'
            self.assertEqual(t._run(scheduled, NOW), 0)
            self.assertEqual(state["last_digest"], TODAY.isoformat())
            scan.assert_not_called()


if __name__ == "__main__":
    unittest.main()
