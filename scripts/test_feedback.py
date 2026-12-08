#!/usr/bin/env python3
"""Offline contract tests for feedback confirmation and durable delivery.

Run:  python scripts/test_feedback.py
"""
from __future__ import annotations

import base64
import json
import logging
import os
import pathlib
import sys
import tempfile
import threading
import time
import types
import unittest
from datetime import datetime, timezone
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori import feedback, report_excerpt  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.storage import paths as storage_paths  # noqa: E402


def wait_for(predicate, timeout: float = 1.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("timed out waiting for feedback sender")
        time.sleep(0.005)


def spool_files(acts: feedback.FeedbackActs) -> list[pathlib.Path]:
    return sorted(acts._outbox_dir.glob("*.json"))


class FeedbackTests(unittest.TestCase):
    def setUp(self) -> None:
        self.acts: list[feedback.FeedbackActs] = []
        self._tmp = tempfile.TemporaryDirectory()
        self._prior_home = os.environ.get("VORI_HOME")
        os.environ["VORI_HOME"] = self._tmp.name

    def tearDown(self) -> None:
        for acts in self.acts:
            acts.stop_for_tests()
        mock.patch.stopall()
        if self._prior_home is None:
            os.environ.pop("VORI_HOME", None)
        else:
            os.environ["VORI_HOME"] = self._prior_home
        self._tmp.cleanup()

    def make_acts(self, transport=mock.DEFAULT, *lines: str, **overrides) -> feedback.FeedbackActs:
        if transport is mock.DEFAULT:
            transport = mock.Mock(return_value={"status": "received"})
        acts = feedback.FeedbackActs(session_id="current", transport=transport, **overrides)
        self.acts.append(acts)
        if lines:
            preview = report_excerpt.ExcerptPreview(lines=list(lines))
            mock.patch.object(feedback, "build_preview", return_value=preview).start()
        mock.patch.object(
            feedback,
            "_credentials",
            return_value=({}, {"report_key": "r_abcdefghijklmnopqrstuv"}),
        ).start()
        return acts

    def confirm(self, acts: feedback.FeedbackActs) -> bytes:
        ok, _, _ = acts.excerpt({"action": "build"})
        self.assertTrue(ok)
        ok, _, _ = acts.excerpt({"action": "confirm"})
        self.assertTrue(ok)
        assert acts.confirmation is not None
        return acts.confirmation.body

    def test_only_bug_reports_may_request_an_excerpt(self):
        transport = mock.Mock()
        acts = self.make_acts(transport)
        for kind in ("feature", "feedback"):
            ok, why, _ = acts.submit(
                {"kind": kind, "title": "t", "text": "d", "include_log": True}
            )
            self.assertFalse(ok)
            self.assertIn("bug report", why)
        transport.assert_not_called()
        self.assertEqual(spool_files(acts), [])

    def test_report_with_no_confirmed_excerpt_sends_no_excerpt_request(self):
        calls = []
        acts = self.make_acts(
            lambda url, payload, timeout, headers: calls.append(
                (url, payload, timeout, headers)
            )
        )
        ok, _, data = acts.submit({"kind": "bug", "title": "t", "text": "d"})
        self.assertTrue(ok)
        wait_for(lambda: not spool_files(acts))
        self.assertEqual(
            len(calls), 1, "a report without a confirmation sent an excerpt"
        )
        self.assertEqual(calls[0][0], f"{CFG.API_BASE_URL}/api/feedback")
        self.assertFalse(any(url.endswith("/excerpt") for url, *_ in calls))
        self.assertEqual(
            set(calls[0][1]),
            {
                "v", "report_id", "type", "title", "text",
                "app_version", "os", "report_key",
            },
        )
        self.assertEqual(calls[0][1]["report_id"], data["reference"])
        self.assertNotIn("install_id", calls[0][1])

    def test_feature_request_omits_bug_only_fields(self):
        calls = []
        acts = self.make_acts(
            lambda url, payload, timeout, headers: calls.append((url, payload))
        )
        ok, _, _ = acts.submit({"kind": "feature", "title": "t", "text": "d"})
        self.assertTrue(ok)
        wait_for(lambda: not spool_files(acts))
        self.assertEqual(len(calls), 1)
        self.assertNotIn("app_version", calls[0][1])
        self.assertNotIn("os", calls[0][1])
        self.assertNotIn("install_id", calls[0][1])

    def test_edit_after_confirmation_sends_nothing_until_reconfirmed(self):
        calls = []
        acts = self.make_acts(
            lambda url, payload, timeout, headers: calls.append((url, payload)),
            "keep me",
            "remove me",
        )
        self.confirm(acts)
        acts.excerpt({"action": "remove", "line": 2})
        self.assertIsNone(acts.confirmation)

        ok, why, _ = acts.submit(
            {"kind": "bug", "title": "t", "text": "d", "include_log": True}
        )
        self.assertFalse(ok)
        self.assertIn("Confirm", why)
        self.assertEqual(calls, [], "the edited preview reached the transport")

        ok, _, _ = acts.excerpt({"action": "confirm"})
        self.assertTrue(ok)
        ok, _, _ = acts.submit(
            {"kind": "bug", "title": "t", "text": "d", "include_log": True}
        )
        self.assertTrue(ok)
        wait_for(lambda: len(calls) == 2)
        self.assertEqual(calls[1][1]["excerpt"].encode("utf-8"), b"keep me\n")

    def test_excerpt_route_receives_byte_identical_confirmed_body(self):
        calls = []
        acts = self.make_acts(
            lambda url, payload, timeout, headers: calls.append(
                (url, payload, timeout, headers, threading.current_thread())
            ),
            "snowman ☃",
            "plain",
        )
        confirmed = self.confirm(acts)
        digest = acts.confirmation.digest if acts.confirmation else ""

        started = time.monotonic()
        ok, _, data = acts.submit(
            {"kind": "bug", "title": "t", "text": "d", "include_log": True}
        )
        self.assertLess(time.monotonic() - started, 0.1)
        self.assertTrue(ok)
        wait_for(lambda: len(calls) == 2)
        report_url, report, timeout, _, worker = calls[0]
        excerpt_url, excerpt, _, _, _ = calls[1]
        self.assertEqual(report_url, f"{CFG.API_BASE_URL}/api/feedback")
        self.assertEqual(
            set(report),
            {
                "v", "report_id", "type", "title", "text",
                "app_version", "os", "report_key",
            },
        )
        self.assertNotIn("install_id", report)
        self.assertEqual(timeout, 3.0)
        self.assertIsNot(worker, threading.current_thread())
        self.assertTrue(worker.daemon)
        self.assertEqual(excerpt_url, f"{report_url}/{data['reference']}/excerpt")
        self.assertEqual(excerpt["excerpt"].encode("utf-8"), confirmed)
        self.assertEqual(excerpt["digest"], digest)
        self.assertEqual(excerpt["bytes"], len(confirmed))

    def test_submit_while_delivery_in_flight_stays_on_disk_and_drains_later(self):
        # Half one of the bug: a second submit while the first is still
        # being delivered must never be silently dropped. There is no
        # "occupied, so refuse" branch left to trigger — the fix is that
        # submit() always spools first, so this exercises the same overlap
        # scenario the old BackgroundSender-based bug lost silently.
        entered = threading.Event()
        release = threading.Event()

        def block(_url, _payload, _timeout, _headers):
            entered.set()
            release.wait(1.0)
            return {"status": "received"}

        acts = self.make_acts(block)
        started = time.monotonic()
        ok1, _, data1 = acts.submit({"kind": "feedback", "title": "one", "text": "d"})
        self.assertLess(time.monotonic() - started, 0.1)
        self.assertTrue(ok1)
        self.assertTrue(entered.wait(0.5))

        ok2, _, data2 = acts.submit({"kind": "feedback", "title": "two", "text": "d"})
        self.assertTrue(ok2)
        on_disk = {p.stem for p in spool_files(acts)}
        self.assertEqual(on_disk, {data1["reference"], data2["reference"]})

        release.set()
        wait_for(lambda: not spool_files(acts))

    def test_status_stays_queued_while_undelivered_then_reads_sent_and_logs_delivered(self):
        # The sheet used to say "queued" forever, even after the server had the
        # report. `feedback_status` is the poll that lets it say "Sent".
        events = []
        fake_ui = types.SimpleNamespace(
            event=lambda kind, text, level=0: events.append(text),
            QUIET=0, NORMAL=1, DEBUG=2, KIND_NOTICE="notice",
        )
        mock.patch.object(feedback, "ui", fake_ui).start()
        calls = []
        succeed = threading.Event()

        def gate(_url, payload, _timeout, _headers):
            calls.append(payload)
            if not succeed.is_set():
                raise OSError("offline")
            return {"status": "received"}

        acts = self.make_acts(gate, retry_backoff_s=lambda attempt: 0.01)
        ok, _, data = acts.submit({"kind": "bug", "title": "t", "text": "d"})
        ref = data["reference"]
        wait_for(lambda: len(calls) >= 2)
        self.assertEqual(acts.status({"reference": ref}), (True, "queued", {"reference": ref, "status": "queued"}))
        self.assertFalse(any("delivered" in e for e in events))

        succeed.set()
        wait_for(lambda: acts.status({"reference": ref})[1] == "sent")
        self.assertTrue(any(f"{ref}: delivered" in e for e in events), events)
        self.assertTrue(any(f"{ref}: queued" in e for e in events), events)

    def test_status_refuses_a_malformed_reference_and_reports_an_unseen_one_unknown(self):
        acts = self.make_acts()
        self.assertFalse(acts.status({"reference": "../../etc/passwd"})[0])
        self.assertEqual(acts.status({"reference": "P-AAAA-BBBB"})[1], "unknown")

    def test_signed_out_contact_email_rides_the_report_and_is_never_logged(self):
        events = []
        fake_ui = types.SimpleNamespace(
            event=lambda kind, text, level=0: events.append(text),
            QUIET=0, NORMAL=1, DEBUG=2, KIND_NOTICE="notice",
        )
        mock.patch.object(feedback, "ui", fake_ui).start()
        mock.patch.object(feedback, "get_secret", return_value=None).start()
        calls = []
        acts = self.make_acts(lambda url, payload, timeout, headers: calls.append(payload))
        ok, _, _ = acts.submit({"kind": "feature", "title": "t", "text": "d",
                                "contact_email": "  Person@Example.com "})
        self.assertTrue(ok)
        wait_for(lambda: len(calls) == 1)
        self.assertEqual(calls[0]["contact_email"], "person@example.com")
        self.assertFalse(any("example.com" in e for e in events), events)

    def test_contact_email_is_optional_and_dropped_when_signed_in(self):
        mock.patch.object(feedback, "get_secret", return_value=None).start()
        calls = []
        acts = self.make_acts(lambda url, payload, timeout, headers: calls.append(payload))
        acts.submit({"kind": "feedback", "title": "t", "text": "d", "contact_email": ""})
        wait_for(lambda: len(calls) == 1)
        self.assertNotIn("contact_email", calls[0])

        mock.patch.object(feedback, "get_secret", return_value="session-token").start()
        acts.submit({"kind": "feedback", "title": "t2", "text": "d", "contact_email": "a@b.co"})
        wait_for(lambda: len(calls) == 2)
        self.assertNotIn("contact_email", calls[1])

    def test_a_malformed_contact_email_is_refused_before_anything_is_spooled(self):
        mock.patch.object(feedback, "get_secret", return_value=None).start()
        acts = self.make_acts()
        ok, why, _ = acts.submit({"kind": "feedback", "title": "t", "text": "d",
                                  "contact_email": "not an address"})
        self.assertFalse(ok)
        self.assertIn("email", why)
        self.assertEqual(spool_files(acts), [])

    def test_previous_process_record_delivered_on_construction(self):
        # Half two of the bug: nothing survived a restart. A record left on
        # disk by an earlier process must be delivered without any submit()
        # call — proving the drain itself, not submit(), owns delivery.
        outbox = storage_paths.feedback_outbox_dir()
        outbox.mkdir(parents=True, exist_ok=True)
        envelope = {
            "v": 1,
            "spooled_at_ms": 0,
            "record": {
                "v": 1,
                "report_id": "P-PREV-0001",
                "type": "feedback",
                "title": "left over",
                "text": "from a previous process",
            },
        }
        (outbox / "P-PREV-0001.json").write_text(
            json.dumps(envelope), encoding="utf-8"
        )

        calls = []
        acts = self.make_acts(
            lambda url, payload, timeout, headers: calls.append((url, payload))
        )
        wait_for(lambda: len(calls) == 1)
        self.assertEqual(calls[0][1]["report_id"], "P-PREV-0001")
        wait_for(lambda: not (outbox / "P-PREV-0001.json").exists())

    def test_record_removed_only_after_confirmed_success_never_after_failure(self):
        calls = []
        proceed_second = threading.Event()

        def flaky(_url, payload, _timeout, _headers):
            calls.append(payload)
            if len(calls) == 1:
                raise OSError("offline")
            proceed_second.wait(1.0)
            return {"status": "received"}

        acts = self.make_acts(flaky, retry_backoff_s=lambda attempt: 0.0)
        ok, _, data = acts.submit({"kind": "feedback", "title": "t", "text": "d"})
        self.assertTrue(ok)
        spool_path = acts._outbox_dir / f"{data['reference']}.json"

        wait_for(lambda: len(calls) == 2)
        # The second attempt is now blocked inside `flaky`, before `_deliver`
        # has returned — so no success has been confirmed yet, and the
        # record must still be on disk.
        self.assertTrue(
            spool_path.exists(),
            "the record was removed before a confirmed success",
        )

        proceed_second.set()
        wait_for(lambda: not spool_path.exists())
        self.assertEqual(len(calls), 2, "a delivered report was retried again")

    def test_excerpt_survives_spool_round_trip_byte_identical(self):
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def blocking(url, payload, timeout, headers):
            calls.append((url, payload))
            if len(calls) == 1:
                entered.set()
                release.wait(1.0)
            return {"status": "received"}

        acts = self.make_acts(blocking, "snowman ☃", "plain")
        confirmed = self.confirm(acts)

        ok, _, data = acts.submit(
            {"kind": "bug", "title": "t", "text": "d", "include_log": True}
        )
        self.assertTrue(ok)
        self.assertTrue(entered.wait(0.5))

        # Mid-flight: the spool file on disk must hold the base64-encoded
        # excerpt body, never the raw bytes `_deliver` operates on — bytes
        # are not JSON-serializable, so a spool holding raw bytes would
        # mean this file could never have been written at all.
        spool_path = acts._outbox_dir / f"{data['reference']}.json"
        envelope = json.loads(spool_path.read_text(encoding="utf-8"))
        spooled_excerpt = envelope["record"]["excerpt"]
        self.assertIsInstance(spooled_excerpt["body"], str)
        self.assertEqual(base64.b64decode(spooled_excerpt["body"]), confirmed)

        release.set()
        wait_for(lambda: len(calls) == 2)
        wait_for(lambda: not spool_path.exists())
        excerpt_payload = calls[1][1]
        self.assertEqual(excerpt_payload["excerpt"].encode("utf-8"), confirmed)

    def test_retention_drops_aged_record_and_logs_it(self):
        outbox = storage_paths.feedback_outbox_dir()
        outbox.mkdir(parents=True, exist_ok=True)
        stale_path = outbox / "P-OLD1-0000.json"
        stale_path.write_text(
            json.dumps({
                "v": 1,
                "spooled_at_ms": 0,
                "record": {
                    "v": 1,
                    "report_id": "P-OLD1-0000",
                    "type": "feedback",
                    "title": "old",
                    "text": "old",
                },
            }),
            encoding="utf-8",
        )
        old_ts = time.time() - feedback.OUTBOX_MAX_AGE_S - 60
        os.utime(stale_path, (old_ts, old_ts))

        transport = mock.Mock()
        self.make_acts(transport)
        wait_for(lambda: not stale_path.exists())
        transport.assert_not_called()

        log_path = storage_paths.logs() / (
            f"feedback/{datetime.now(timezone.utc):%Y-%m-%d}.jsonl"
        )
        rows = [
            json.loads(line)
            for line in log_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["report_id"], "P-OLD1-0000")
        self.assertEqual(rows[0]["reason"], "age")

    def test_retention_caps_spool_at_a_bounded_count(self):
        # Every attempt on every one of these three reports fails and is
        # now logged (the feature this file otherwise tests) — silenced
        # here since this test is about the count cap, not the log line.
        # Started rather than scoped to a `with`: the two survivors keep
        # retrying with a 0 s backoff past this method's own return, and
        # `tearDown` only stops that thread (before undoing this patch)
        # a few lines further down — a `with` here would unpatch first and
        # let the still-spinning drain thread hit the real `ui.event`.
        mock.patch.object(
            feedback, "ui", types.SimpleNamespace(event=lambda *a, **k: None),
        ).start()
        with mock.patch.object(feedback, "OUTBOX_MAX_RECORDS", 2):
            def always_fails(*_args):
                raise OSError("offline")

            acts = self.make_acts(always_fails, retry_backoff_s=lambda attempt: 0.0)
            refs = []
            for title in ("one", "two", "three"):
                ok, _, data = acts.submit(
                    {"kind": "feedback", "title": title, "text": "d"}
                )
                self.assertTrue(ok)
                refs.append(data["reference"])
                time.sleep(0.01)  # distinct mtimes so oldest-first is unambiguous

            wait_for(lambda: len(spool_files(acts)) <= 2)
            remaining = {p.stem for p in spool_files(acts)}
            self.assertEqual(remaining, {refs[1], refs[2]})

    def test_transport_failure_is_logged_quietly_but_never_reaches_the_machine_channel(self):
        # A transient delivery failure retries; it is not a drop, so it
        # never touches the machine-channel telemetry `statistics_sender.py`
        # also stays silent on. But it must reach session.log (QUIET, via
        # `ui.event`) with the report id, the attempt number and the
        # exception's own reason — and never the report's own title/text or
        # any credential value, which is what the reason string must not
        # accidentally quote back.
        events = []
        fake_ui = types.SimpleNamespace(
            event=lambda kind, text, level=0: events.append((kind, text, level)),
            QUIET=0, NORMAL=1, DEBUG=2, KIND_NOTICE="notice",
        )
        machine_record = mock.Mock()
        fake_machine = types.ModuleType("vori.storage.machine")
        fake_machine.record = machine_record

        attempts = 0

        def fail_once_then_succeed(_url, _payload, _timeout, _headers):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OSError("offline")
            return {"status": "received"}

        captured = []

        class Capture(logging.Handler):
            def emit(self, record):
                captured.append(record)

        handler = Capture()
        root = logging.getLogger()
        root.addHandler(handler)
        previous_level = root.level
        root.setLevel(logging.DEBUG)
        try:
            # `mock.patch.object(feedback, "ui", ...)` rather than patching
            # `sys.modules["vori.ui"]`: `feedback.py` binds `ui` at module
            # import time (`from . import ui`), and once that attribute is
            # cached on the `vori` package — which an earlier test's own
            # real, unpatched delivery failure does — a `sys.modules` swap
            # stops reaching it (the well-known `from pkg import name`
            # caching gotcha). Patching the name in `feedback`'s own
            # namespace is what `_credentials` already does above, for the
            # same reason.
            with mock.patch.object(feedback, "ui", fake_ui), mock.patch.dict(
                sys.modules, {"vori.storage.machine": fake_machine}
            ):
                acts = self.make_acts(
                    fail_once_then_succeed, retry_backoff_s=lambda attempt: 0.0
                )
                ok, _, data = acts.submit(
                    {"kind": "feedback", "title": "the secret title",
                     "text": "the secret body"}
                )
                self.assertTrue(ok)
                spool_path = acts._outbox_dir / f"{data['reference']}.json"
                wait_for(lambda: not spool_path.exists())
        finally:
            root.removeHandler(handler)
            root.setLevel(previous_level)

        self.assertEqual(attempts, 2, "the failed attempt was never retried")
        machine_record.assert_not_called()
        # never through the stdlib logging module — ui.event is the one seam
        self.assertEqual([record.getMessage() for record in captured], [])

        failures = [e for e in events if "delivery attempt" in e[1]]
        self.assertEqual(len(failures), 1, "exactly the one failed attempt, not the retry that succeeded")
        kind, text, level = failures[0]
        self.assertEqual(kind, fake_ui.KIND_NOTICE)
        self.assertEqual(level, fake_ui.QUIET)
        self.assertIn(data["reference"], text)
        self.assertIn("attempt 1", text)
        self.assertIn("OSError", text)
        self.assertIn("offline", text)
        self.assertNotIn("secret title", text)
        self.assertNotIn("secret body", text)
        self.assertNotIn("report_key", text)
        for _kind, line, _level in events:
            self.assertNotIn("secret", line)
        self.assertTrue(any("delivered" in e[1] and data["reference"] in e[1] for e in events),
                        "a delivery leaves a line, so an empty outbox can be told from never-spooled")

    def test_a_credentials_failure_is_logged_by_name(self):
        # `_credentials()` raising (no keychain session, no install.json) is
        # a delivery failure like any other from `_drain`'s point of view —
        # it must show up the same way, so "no credentials" is diagnosable
        # from session.log alone instead of an empty outbox and a guess.
        events = []
        fake_ui = types.SimpleNamespace(
            event=lambda kind, text, level=0: events.append((kind, text, level)),
            QUIET=0, NORMAL=1, DEBUG=2, KIND_NOTICE="notice",
        )

        transport = mock.Mock()
        acts = feedback.FeedbackActs(
            session_id="current", transport=transport,
            retry_backoff_s=lambda attempt: 0.0,
        )
        self.acts.append(acts)
        mock.patch.object(
            feedback, "_credentials",
            side_effect=RuntimeError("Could not load the anonymous feedback key."),
        ).start()

        with mock.patch.object(feedback, "ui", fake_ui):
            ok, _, _ = acts.submit({"kind": "feedback", "title": "t", "text": "d"})
            self.assertTrue(ok)
            wait_for(lambda: any("delivery attempt" in e[1] for e in events))
            # every retry raises the same way with a 0 s backoff — stop the
            # drain now, still under the patch, rather than let it spin.
            acts.stop_for_tests()

        transport.assert_not_called()
        failure = next(e for e in events if "delivery attempt" in e[1])
        self.assertIn("RuntimeError", failure[1])
        self.assertIn("anonymous feedback key", failure[1])

    def _capture_ui(self):
        events = []
        fake_ui = types.SimpleNamespace(
            event=lambda kind, text, level=0: events.append((kind, text, level)),
            QUIET=0, NORMAL=1, DEBUG=2, KIND_NOTICE="notice",
        )
        mock.patch.object(feedback, "ui", fake_ui).start()
        return events

    def test_refused_submits_and_excerpts_leave_a_log_line_without_the_content(self):
        events = self._capture_ui()
        acts = self.make_acts()
        self.assertFalse(acts.submit({"kind": "", "title": "t", "text": "d"})[0])
        self.assertFalse(acts.submit({"kind": "bug", "title": "", "text": "SECRET"})[0])
        self.assertFalse(acts.submit(
            {"kind": "bug", "title": "t", "text": "d", "include_log": True})[0])
        self.assertFalse(acts.excerpt({"action": "confirm"})[0])
        lines = [e[1] for e in events]
        for reason in ("Choose a feedback type.", "Add a title and some detail.",
                       "Confirm the log excerpt before submitting.",
                       "Open the log preview first."):
            self.assertTrue(any(reason in line for line in lines), reason)
        self.assertTrue(all(e[2] == 0 for e in events), "QUIET, like the delivery lines")
        self.assertFalse(any("SECRET" in line for line in lines))

    def test_a_spool_write_failure_is_logged_and_still_raised_to_the_ack(self):
        events = self._capture_ui()
        acts = self.make_acts()
        mock.patch.object(acts, "_spool_put", side_effect=OSError("disk full")).start()
        with self.assertRaises(OSError):
            acts.submit({"kind": "feedback", "title": "t", "text": "d"})
        self.assertTrue(any("OSError" in e[1] and "disk full" in e[1] for e in events))

    def test_a_dead_outbox_is_logged_and_does_not_kill_the_drain(self):
        events = self._capture_ui()
        acts = self.make_acts(retry_backoff_s=lambda attempt: 0.0)
        real = acts._apply_retention
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("outbox gone")
            return real()

        mock.patch.object(acts, "_apply_retention", flaky).start()
        mock.patch.object(feedback, "_POLL_INTERVAL_S", 0.01).start()
        with acts._condition:
            acts._condition.notify()
        wait_for(lambda: any("outbox unreadable" in e[1] for e in events))
        ok, _, data = acts.submit({"kind": "feedback", "title": "t", "text": "d"})
        self.assertTrue(ok)
        path = acts._outbox_dir / f"{data['reference']}.json"
        wait_for(lambda: not path.exists())
        self.assertTrue(acts._drain_thread.is_alive())

    def test_a_corrupt_spool_file_is_logged_when_dropped(self):
        events = self._capture_ui()
        acts = self.make_acts()
        (acts._outbox_dir / "P-BAD.json").write_text("{nope", encoding="utf-8")
        with acts._condition:
            acts._condition.notify()
        wait_for(lambda: any("P-BAD" in e[1] and "unreadable" in e[1] for e in events), 3.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
