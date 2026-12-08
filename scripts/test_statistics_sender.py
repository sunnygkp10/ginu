#!/usr/bin/env python3
"""Offline contract tests for the isolated usage-statistics sender.

    python3 scripts/test_statistics_sender.py
"""

from __future__ import annotations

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
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vori import __version__  # noqa: E402
from vori import background_transport  # noqa: E402
from vori import statistics_sender as stats  # noqa: E402
from vori.config import CFG  # noqa: E402


def wait_for(predicate, timeout: float = 1.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("timed out waiting for sender thread")
        time.sleep(0.005)


class StatisticsSenderTests(unittest.TestCase):
    def setUp(self):
        # run_offline_tests.py exports VORI_STATS=0; these tests exercise the
        # consent gate itself, so put the switch back for each one.
        patcher = mock.patch.object(CFG, "STATS", True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def sender(self, transport, **overrides):
        defaults = {
            "transport": transport,
            "allowed": lambda: True,
            "get_install_id": lambda: "i_test",
            "now_ms": lambda: 1_757_900_000_000,
            "os_family": lambda: "macos",
            "jitter": lambda low, high: 0,
        }
        defaults.update(overrides)
        return stats.StatisticsSender(**defaults)

    def test_payload_has_exactly_the_six_designed_keys(self):
        calls = []
        sender = self.sender(lambda url, payload, timeout: calls.append(
            (url, payload, timeout)))
        sender.start()
        wait_for(lambda: bool(calls))
        sender.stop_for_tests()

        url, payload, timeout = calls[0]
        self.assertEqual(url, f"{CFG.API_BASE_URL}/api/stats")
        self.assertEqual(timeout, 3.0)
        self.assertEqual(set(payload), {
            "v", "install_id", "event", "at_ms", "app_version", "os"
        })
        self.assertEqual(payload, {
            "v": 1,
            "install_id": "i_test",
            "event": "start",
            "at_ms": 1_757_900_000_000,
            "app_version": __version__,
            "os": "macos",
        })

    def _allowed_under(self, settings):
        fake_runtime = mock.Mock()
        fake_runtime.snapshot.return_value = (settings, 1)
        with mock.patch.object(stats.runtime, "get", return_value=fake_runtime):
            return stats._allowed()

    def test_reporting_off_sends_nothing_and_mints_nothing(self):
        settings = {"reporting": {"enabled": False, "decided_at": "2026-10-02T09:00:00Z"}}
        transport = mock.Mock()
        get_install_id = mock.Mock(return_value="i_should_not_exist")
        fake_runtime = mock.Mock()
        fake_runtime.snapshot.return_value = (settings, 1)
        with mock.patch.object(stats.runtime, "get", return_value=fake_runtime):
            sender = self.sender(
                transport, allowed=stats._allowed, get_install_id=get_install_id
            )
            sender.start()
            wait_for(lambda: not sender._in_flight)
            sender.stop_for_tests()
        transport.assert_not_called()
        get_install_id.assert_not_called()

    def test_unanswered_gate_sends_nothing(self):
        # enabled without a recorded answer is not consent.
        self.assertFalse(self._allowed_under(
            {"reporting": {"enabled": True, "decided_at": ""}}))
        self.assertFalse(self._allowed_under({}))
        self.assertFalse(self._allowed_under(
            {"reporting": {"enabled": False, "decided_at": ""}}))

    def test_legacy_statistics_switch_is_never_consent(self):
        # An install that carried statistics.on=True without an act of the
        # user's must read as not consented; the field is no longer read.
        legacy = {"on": True, "disclosed_at_ms": 1_757_900_000_000}
        self.assertFalse(self._allowed_under({"statistics": legacy}))
        self.assertFalse(self._allowed_under({
            "statistics": legacy,
            "reporting": {"enabled": False, "decided_at": "2026-10-02T09:00:00Z"}}))

    def test_only_an_answered_yes_allows_sending(self):
        self.assertTrue(self._allowed_under(
            {"reporting": {"enabled": True, "decided_at": "2026-10-02T09:00:00Z"}}))

    def test_stats_off_blocks_sending_despite_recorded_consent(self):
        consent = {"reporting": {"enabled": True, "decided_at": "2026-10-02T09:00:00Z"}}
        self.assertTrue(self._allowed_under(consent))
        with mock.patch.object(CFG, "STATS", False):
            self.assertFalse(self._allowed_under(consent))

    def test_gate_answered_off_then_profile_opened_stays_off(self):
        # The refusal side of the consent: the gate records "off", the
        # slice is seeded from that record, and nothing else in Settings
        # (Profile used to arm statistics on render) can move it.
        import tempfile
        from vori.config import CFG
        from vori.onboarding import record
        from vori.state import runtime, settingspen, statistics
        CFG.STATE_STORE = True
        old_home = os.environ.get("VORI_HOME")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                os.environ["VORI_HOME"] = tmp
                rec = record.FirstRunRecord()
                rec.reporting = {"enabled": False, "disclosure_version": "v1",
                                 "decided_at": "2026-10-02T09:00:00Z"}
                record.save(rec)
                runtime.reset()
                settingspen.reset_for_tests()
                runtime.get()
                settingspen.note_reporting()

                class Server:
                    acts: dict = {}

                    def register_act(self, name, fn):
                        self.acts[name] = fn

                server = Server()
                statistics.register(server)  # what opening Profile reaches
                self.assertNotIn("set_statistics", server.acts)
                self.assertFalse(stats._allowed())
                data, _v = runtime.get().snapshot("settings")
                self.assertNotIn("statistics", data)
                self.assertIs(data["reporting"]["enabled"], False)
        finally:
            settingspen.reset_for_tests()
            runtime.reset()
            CFG.STATE_STORE = False
            if old_home is None:
                os.environ.pop("VORI_HOME", None)
            else:
                os.environ["VORI_HOME"] = old_home

    def test_blocking_transport_never_blocks_caller_and_overlap_is_dropped(self):
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def blocked(url, payload, timeout):
            calls.append((url, payload, timeout, threading.current_thread()))
            entered.set()
            release.wait(1.0)  # deliberately longer than the required timeout

        sender = self.sender(blocked)
        before = time.monotonic()
        sender.start()
        elapsed = time.monotonic() - before
        self.assertLess(elapsed, 0.1, "start waited for the transport")
        self.assertTrue(entered.wait(0.5))
        self.assertEqual(calls[0][2], 3.0, "transport did not receive the timeout")
        self.assertIsNot(calls[0][3], threading.current_thread())
        self.assertTrue(calls[0][3].daemon, "transport thread is not a daemon")
        self.assertFalse(sender.send("heartbeat"), "overlap was queued, not dropped")
        release.set()
        wait_for(lambda: not sender._in_flight)
        time.sleep(0.03)
        self.assertEqual(len(calls), 1, "the dropped overlap reached the transport")
        sender.stop_for_tests()

    def test_failure_is_only_an_in_memory_count_and_never_machine_log(self):
        # Three channels, not one. `vori.ui.event` is the seam vori reports
        # through, but a direct `machine.record` or a plain `logging` call
        # reaches the same file without passing it — and a sender that
        # announces every offline moment turns a best-effort background
        # request into a visible fault the user did not ask about (§4.2).
        machine_log = mock.Mock()
        fake_ui = types.ModuleType("vori.ui")
        fake_ui.event = machine_log
        fake_ui.diagnostic = machine_log
        machine_record = mock.Mock()
        fake_machine = types.ModuleType("vori.storage.machine")
        fake_machine.record = machine_record
        attempts = 0

        def fail(_url, _payload, _timeout):
            nonlocal attempts
            attempts += 1
            raise OSError("offline")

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
            with mock.patch.dict(
                sys.modules, {"vori.ui": fake_ui, "vori.storage.machine": fake_machine}
            ):
                sender = self.sender(fail)
                sender.start()
                wait_for(lambda: sender.failures == 1)
                time.sleep(0.03)
                sender.stop_for_tests()
        finally:
            root.removeHandler(handler)
            root.setLevel(previous_level)
        self.assertEqual(sender.failures, 1)
        self.assertEqual(attempts, 1, "a failed report was retried")
        machine_log.assert_not_called()
        machine_record.assert_not_called()
        self.assertEqual(
            [record.getMessage() for record in captured],
            [],
            "a delivery failure reached the log instead of staying an in-memory count",
        )

    def test_heartbeat_runs_on_the_cadence_and_off_cancels_future_sends(self):
        events = []
        consent = {"allowed": True}
        sender = self.sender(
            lambda _url, payload, _timeout: events.append(payload["event"]),
            allowed=lambda: consent["allowed"],
        )
        with mock.patch.object(stats, "HEARTBEAT_S", 0.02), \
                mock.patch.object(stats, "JITTER_S", 0):
            sender.start()
            wait_for(lambda: events[:2] == ["start", "heartbeat"])
            consent["allowed"] = False
            time.sleep(0.06)
            sender.end()
            sender.stop_for_tests()
        self.assertEqual(events, ["start", "heartbeat"])

    def test_clean_shutdown_sends_end_and_occupied_sender_drops_it(self):
        events = []
        sender = self.sender(
            lambda _url, payload, _timeout: events.append(payload["event"])
        )
        sender.start()
        wait_for(lambda: events == ["start"])
        self.assertTrue(sender.end())
        wait_for(lambda: events == ["start", "end"])

        entered = threading.Event()
        release = threading.Event()
        occupied_events = []

        def blocked(_url, payload, _timeout):
            occupied_events.append(payload["event"])
            entered.set()
            release.wait(1.0)

        occupied = self.sender(blocked)
        occupied.start()
        self.assertTrue(entered.wait(0.5))
        self.assertFalse(occupied.end(), "end was queued behind an active request")
        release.set()
        wait_for(lambda: not occupied._thread.is_alive())
        self.assertEqual(occupied_events, ["start"])

    def test_heartbeat_jitter_is_bounded_to_plus_or_minus_one_minute(self):
        low = self.sender(mock.Mock(), jitter=lambda a, b: a)
        high = self.sender(mock.Mock(), jitter=lambda a, b: b)
        self.assertEqual(low._heartbeat_delay_s(), 540)
        self.assertEqual(high._heartbeat_delay_s(), 660)

    def test_os_is_only_the_platform_system_family(self):
        expected = {"Darwin": "macos", "Windows": "windows", "Linux": "linux"}
        for system, family in expected.items():
            with self.subTest(system=system), \
                    mock.patch.object(stats.platform, "system", return_value=system):
                self.assertEqual(stats._os_family(), family)

    def test_default_transport_is_an_offline_post_with_compact_json(self):
        payload = {"v": 1, "event": "start"}
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b""
        with mock.patch.object(
            background_transport.urllib.request, "urlopen", return_value=response
        ) as open_:
            background_transport.post_json(stats.ENDPOINT, payload, stats.TIMEOUT_S)
        request = open_.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(json.loads(request.data), payload)
        self.assertEqual(open_.call_args.kwargs, {"timeout": 3.0})
        self.assertNotIn("Authorization", request.headers)

    def test_first_allowed_send_mints_and_uses_only_install_id(self):
        payloads = []
        prior_home = os.environ.get("VORI_HOME")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                os.environ["VORI_HOME"] = tmp
                sender = stats.StatisticsSender(
                    transport=lambda _url, payload, _timeout: payloads.append(payload),
                    allowed=lambda: True,
                    now_ms=lambda: 1,
                    os_family=lambda: "linux",
                    jitter=lambda low, high: 0,
                )
                self.assertFalse((pathlib.Path(tmp) / "install.json").exists())
                sender.start()
                wait_for(lambda: bool(payloads))
                sender.stop_for_tests()
                record = json.loads(
                    (pathlib.Path(tmp) / "install.json").read_text(encoding="utf-8")
                )
                self.assertEqual(payloads[0]["install_id"], record["install_id"])
                self.assertNotIn("report_key", payloads[0])
        finally:
            if prior_home is None:
                os.environ.pop("VORI_HOME", None)
            else:
                os.environ["VORI_HOME"] = prior_home

    def _boot_with_record(self, enabled, seed):
        """The real settings slice and first-run record, the boot order
        reduced to: (optionally) seed the choice, then start the sender."""
        from vori.onboarding import acts, record
        from vori.state import runtime, settingspen
        prior_home = os.environ.get("VORI_HOME")
        prior_flag = CFG.STATE_STORE
        calls = []
        try:
            with tempfile.TemporaryDirectory() as tmp:
                os.environ["VORI_HOME"] = tmp
                CFG.STATE_STORE = True
                runtime.reset()
                settingspen.reset_for_tests()
                runtime.get()
                record.save(record.FirstRunRecord(reporting={
                    "enabled": enabled, "disclosure_version": "1",
                    "decided_at": "2026-10-07T11:01:49Z"}))
                if seed:
                    acts.seed_reporting()
                sender = stats.StatisticsSender(
                    transport=lambda url, payload, timeout: calls.append(payload),
                    get_install_id=lambda: "i_test",
                    os_family=lambda: "macos",
                    jitter=lambda low, high: 0,
                )
                sender.start()
                wait_for(lambda: not sender._in_flight)
                sender.stop_for_tests()
        finally:
            settingspen.reset_for_tests()
            runtime.reset()
            CFG.STATE_STORE = prior_flag
            if prior_home is None:
                os.environ.pop("VORI_HOME", None)
            else:
                os.environ["VORI_HOME"] = prior_home
        return calls

    def test_boot_start_is_sent_when_consent_was_seeded_first(self):
        calls = self._boot_with_record(enabled=True, seed=True)
        self.assertEqual([c["event"] for c in calls], ["start"])

    def test_boot_start_is_dropped_if_consent_is_not_seeded_first(self):
        # The bug: the slice still holds the schema default at start().
        self.assertEqual(self._boot_with_record(enabled=True, seed=False), [])

    def test_boot_sends_nothing_when_consent_is_off(self):
        self.assertEqual(self._boot_with_record(enabled=False, seed=True), [])

    def test_session_seeds_consent_before_starting_the_sender(self):
        source = (ROOT / "vori" / "session.py").read_text(encoding="utf-8")
        start = source.index("self._statistics_sender.start()")
        seed = source.rindex("seed_reporting()", 0, start)
        self.assertGreater(seed, source.rindex("state_restore.restore()", 0, start))

    def test_session_lifecycle_wires_boot_and_clean_shutdown(self):
        source = (ROOT / "vori" / "session.py").read_text(encoding="utf-8")
        self.assertIn("self._statistics_sender.start()", source)
        self.assertIn("statistics_sender.end()", source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
