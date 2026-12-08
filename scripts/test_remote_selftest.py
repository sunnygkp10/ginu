#!/usr/bin/env python3
"""vori/remote/selftest.py: a native crash in the DTLS stack refuses remote
instead of killing the session.

The refusal side is tested with a child that really dies of SIGSEGV, not a
faked return code: the claim is that a segfault in the child becomes a
sentence in the parent. The pass side runs the real handshake. Then the
controller: a refusing preflight stops `open()` before the server hears of
a session; a passing one lets it through to a fake server.

Run:  python3 scripts/test_remote_selftest.py
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fake_remote_server import FakeServer  # noqa: E402

from vori.remote import selftest  # noqa: E402
from vori.remote.controller import RemoteController  # noqa: E402

GREEN, RED, BOLD, OFF = "\033[32m", "\033[31m", "\033[1m", "\033[0m"


def check(fails: list, cond: bool, good: str, wrong: str) -> bool:
    if cond:
        print(f"  {GREEN}✓{OFF} {good}")
    else:
        fails.append(wrong)
        print(f"  {RED}✗{OFF} {wrong}")
    return cond


class Events(list):
    def __call__(self, what, **fields):
        self.append((what, fields))

    def names(self):
        return [w for w, _ in self]


def _child(code: str):
    """A `run` that executes `code` in a real child instead of the test."""
    def run(argv, **kw):
        kw.pop("env", None)
        return subprocess.run([sys.executable, "-c", code], **kw)
    return run


def _never(*a, **kw):
    raise AssertionError("preflight spawned a child when the cache should hold")


def test_real_handshake_passes_and_caches(fails: list) -> None:
    print(f"\n{BOLD}the real handshake passes, and the verdict is cached{OFF}\n")
    with tempfile.TemporaryDirectory() as td:
        cache = os.path.join(td, "remote-selftest.json")
        ev = Events()
        got = selftest.preflight(cache, event=ev)
        check(fails, got is None and ev.names() == ["dtls_selftest_passed"],
              "a working stack passes the self-test in a child",
              f"preflight returned {got!r}, events {ev!r}")
        stored = json.load(open(cache))
        check(fails, stored["ok"] is True and stored["key"] == selftest.cache_key(),
              "the pass is cached against the exact package versions",
              f"cache held {stored!r}")
        try:
            again = selftest.preflight(cache, run=_never, event=Events())
            check(fails, again is None, "a cached pass spawns nothing",
                  f"cached preflight returned {again!r}")
        except AssertionError as e:
            check(fails, False, "", str(e))


def test_native_crash_refuses(fails: list) -> None:
    print(f"\n{BOLD}a child that segfaults becomes a refusal, not a crash{OFF}\n")
    with tempfile.TemporaryDirectory() as td:
        cache = os.path.join(td, "remote-selftest.json")
        ev = Events()
        got = selftest.preflight(
            cache, event=ev,
            run=_child("import ctypes; ctypes.string_at(0)"))
        check(fails, got is not None and "crashed" in got,
              f"a real SIGSEGV in the child refuses remote: {got!r}",
              f"a segfaulting child gave {got!r}")
        check(fails, ev.names() == ["dtls_selftest_failed"],
              "the crash is logged as dtls_selftest_failed",
              f"events were {ev!r}")
        try:
            again = selftest.preflight(cache, run=_never, event=Events())
            check(fails, again == got,
                  "the refusal is cached: no second crash for the same runtime",
                  f"cached refusal returned {again!r}")
        except AssertionError as e:
            check(fails, False, "", str(e))
        other = selftest.preflight(
            cache, event=Events(), run=_child("raise SystemExit(0)"),
            key=lambda: {"different": "runtime"})
        check(fails, other is None,
              "a different runtime (new versions) re-tests instead of "
              "inheriting the old refusal",
              f"a changed key returned {other!r}")


def test_windows_exception_codes(fails: list) -> None:
    print(f"\n{BOLD}Windows exception exit codes are read as crashes{OFF}\n")
    check(fails, selftest.native_crash(0xC0000005) == "crashed (access violation)",
          "0xC0000005 (the Surface's code) reads as an access violation",
          f"0xC0000005 read as {selftest.native_crash(0xC0000005)!r}")
    check(fails, selftest.native_crash(1) is None and selftest.native_crash(3) is None,
          "ordinary exit codes are not crashes",
          "an ordinary exit code was read as a crash")


def test_handshake_failure_refuses(fails: list) -> None:
    print(f"\n{BOLD}a handshake that fails without crashing still refuses{OFF}\n")
    with tempfile.TemporaryDirectory() as td:
        code = ("import sys; print('handshake failed: RuntimeError: x', "
                f"file=sys.stderr); sys.exit({selftest.EXIT_HANDSHAKE_FAILED})")
        got = selftest.preflight(os.path.join(td, "c.json"), event=Events(),
                                 run=_child(code))
        check(fails, got is not None and "failed a self-test" in got,
              f"exit {selftest.EXIT_HANDSHAKE_FAILED} refuses: {got!r}",
              f"a failed handshake gave {got!r}")


def test_unrelated_failures_let_remote_through(fails: list) -> None:
    print(f"\n{BOLD}a test that could not run never invents a refusal{OFF}\n")
    with tempfile.TemporaryDirectory() as td:
        cache = os.path.join(td, "c.json")
        ev = Events()
        got = selftest.preflight(cache, event=ev,
                                 run=_child("import no_such_module_here"))
        check(fails, got is None and ev.names() == ["dtls_selftest_skipped"],
              "an ordinary Python error in the child lets remote through, logged",
              f"an ImportError child gave {got!r}, events {ev!r}")
        check(fails, not os.path.exists(cache),
              "and is not cached, so the next open tries again",
              "a could-not-run result was cached")

        def hang(argv, **kw):
            raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
        ev = Events()
        got = selftest.preflight(cache, event=ev, run=hang)
        check(fails, got is None and ev.names() == ["dtls_selftest_skipped"],
              "a timeout lets remote through, logged",
              f"a timeout gave {got!r}, events {ev!r}")


def test_controller_refuses_before_the_server(fails: list) -> None:
    print(f"\n{BOLD}the controller: refuse before the server, or go through{OFF}\n")
    secret = "selftest-secret"
    with tempfile.TemporaryDirectory() as td, FakeServer(secret=secret).start() as srv:
        path = os.path.join(td, "remote-secret")
        with open(path, "w") as fh:
            fh.write(secret)
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)

        refused = RemoteController(
            base_url=srv.base_url, secret_path=path,
            preflight=lambda: "its secure-connection library crashed "
                              "(access violation) in a self-test")
        result = refused.open(2700)
        check(fails, not result.ok and result.pairing is None
              and "can't run on this machine" in result.message
              and "access violation" in result.message,
              f"a failed self-test refuses open(): {result.message!r}",
              f"open() with a failing preflight returned {result!r}")
        check(fails, refused.status() == "remote is off",
              "and no session was registered (status stays off)",
              f"status after the refusal: {refused.status()!r}")
        refused.stop()

        calls = []
        passed = RemoteController(
            base_url=srv.base_url, secret_path=path,
            preflight=lambda: calls.append(1))
        result = passed.open(2700)
        check(fails, result.ok and result.pairing is not None and calls == [1],
              "a passing self-test lets open() through to the server",
              f"open() with a passing preflight returned {result!r}, calls {calls}")
        passed.off()
        passed.stop()


def main() -> int:
    fails: list = []
    test_real_handshake_passes_and_caches(fails)
    test_native_crash_refuses(fails)
    test_windows_exception_codes(fails)
    test_handshake_failure_refuses(fails)
    test_unrelated_failures_let_remote_through(fails)
    test_controller_refuses_before_the_server(fails)
    print(f"\n{BOLD}summary{OFF}")
    if fails:
        for f in fails:
            print(f"  {RED}✗{OFF} {f}")
        return 1
    print(f"  {BOLD}a native DTLS crash refuses remote; the session survives{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
