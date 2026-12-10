#!/usr/bin/env python3
"""A machine that has never run vori, booted twice (ON-28, ON-30, §10.3).

This is the phase-end test for the session's side of onboarding, and the
only one that answers the question the whole project exists for: *what
happens the first time?* Everything else here mocks something. This one
scratches `VORI_HOME` **and** `HOME` — so `~/.claude`, `~/.codex` and
every other user-level directory are empty too — boots a real session
over a real websocket, and asks the page's own questions:

  - does `hello` carry every slice, or does a screen open onto `undefined`
  - is `onboarding.step` `"gate"` before acceptance and `"prereqs"` after
  - did the vault come up, and is its `settings.yaml` the declared
    defaults rather than `{}` (acceptance item 2)
  - did anything go wrong loudly enough to reach the conversation as an
    `error` line

Then it does it again, in the same process, against the home the first
boot left — because a first run you cannot resume is not a first run, it
is a first run that restarts (ON-44).

    python scripts/test_fresh_home_boot.py
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import pathlib
import socket
import sys
import tempfile
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FAILS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


class Client:
    """The page, as far as this test is concerned."""

    def __init__(self, port: int):
        from vori.state import ws
        from vori.storage import paths
        self.ws = ws
        secret = paths.launch_key().read_text(encoding="utf-8")
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            (f"GET /ws HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:{port}\r\n"
             f"X-Vori-Key: {secret}\r\n"
             f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
             f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        self.rfile = self.sock.makefile("rb")
        assert b"101" in self.rfile.readline()
        while self.rfile.readline() not in (b"\r\n", b""):
            pass
        self._iter = ws.FrameReader(self.rfile).messages()

    def recv(self, timeout: float = 10.0):
        self.sock.settimeout(timeout)
        try:
            _op, payload = next(self._iter)
            return json.loads(payload.decode())
        except (StopIteration, OSError):
            return None

    def send(self, obj: dict) -> None:
        self.sock.sendall(self.ws.encode_text(json.dumps(obj), mask=True))

    def until(self, pred, timeout: float = 10.0):
        end = time.time() + timeout
        while time.time() < end:
            f = self.recv(max(0.1, end - time.time()))
            if f is None:
                return None
            if pred(f):
                return f
        return None

    def act(self, name: str, **params):
        """Send an act and wait for its ack, the way the page does."""
        rid = os.urandom(4).hex()
        self.send({"type": "act", "act": name, "rid": rid, **params})
        return self.until(lambda m: m.get("rid") == rid)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def _write_legal(home: str) -> dict:
    """A legal manifest for this build. Phase 2 ships the real fixtures in
    `vori-web/`; the session only ever needs the versions and hashes, so
    this is enough to exercise the gate's binding check."""
    terms = b"# Terms (test fixture)\n"
    privacy = b"# Privacy (test fixture)\n"
    legal = {"terms": {"version": "1",
                       "sha256": hashlib.sha256(terms).hexdigest()},
             "privacy": {"version": "1",
                         "sha256": hashlib.sha256(privacy).hexdigest()},
             "disclosure_version": "1"}
    path = os.path.join(home, "legal.json")
    with open(path, "w") as f:
        json.dump(legal, f)
    os.environ["VORI_LEGAL_JSON"] = path
    return legal


#: Every vault lock this run has taken. The lock is held for the process
#: lifetime and released by the kernel on exit (`bootstrap._take_lock`,
#: over the platform `FileLock`) — which is exactly right in production
#: and exactly wrong for booting twice in one process, where the second
#: boot would refuse against the first's lock. `release_locks()` lets them
#: go between boots: the one thing this test has to fake, and it fakes the
#: process exit rather than the lock.
_LOCKS: list = []


def instrument_lock() -> None:
    from vori.storage import bootstrap

    real = bootstrap._take_lock

    def take(path):
        handle = real(path)
        _LOCKS.append(handle)
        return handle
    bootstrap._take_lock = take


def release_locks() -> None:
    while _LOCKS:
        try:
            _LOCKS.pop().release()
        except OSError:
            pass


def boot(tmp: str, label: str):
    """One real session on this home. Returns (session, client, hello)."""
    from vori.config import CFG
    from vori.session import VoiceSession
    from vori.state import memmeta, runtime

    CFG.VAULT = True
    CFG.STATE_STORE = True
    CFG.STATE_SERVER = True
    CFG.STATE_PORT = 0
    CFG.TRIGGERS = False
    CFG.WORKERS = False
    CFG.REMOTE = False
    CFG.VERIFY = False
    CFG.STATS = False
    CFG.STATE_DIR = os.path.join(tmp, "state")
    CFG.TRANSCRIPT_DIR = os.path.join(tmp, "recordings")
    CFG.WORKDIR = tmp
    memmeta.NOTES_DIR = os.path.join(tmp, "notes")
    memmeta.PRIMERS_DIR = os.path.join(tmp, "primers")
    runtime.reset()

    sess = VoiceSession(text_mode=True, no_ears=True)
    started = threading.Thread(target=sess.start, name=f"boot-{label}",
                               daemon=True)
    started.start()
    started.join(240)
    check(not started.is_alive(), f"{label}: the session finished starting")
    if started.is_alive():
        return sess, None, None

    port = sess._state_server.port
    client = Client(port)
    client.send({"type": "have", "versions": {}})
    hello = client.until(lambda m: m.get("type") == "hello", timeout=15)
    return sess, client, hello


def main() -> int:
    print("\n\033[1ma home that has never run vori (§10.3)\033[0m\n")

    real_home = os.environ.get("HOME")
    real_vori_home = os.environ.get("VORI_HOME")

    with tempfile.TemporaryDirectory() as scratch:
        # Both homes. VORI_HOME alone would still let the CLI scanner and
        # every `~`-rooted default read this developer's real machine, and
        # "fresh" has to mean fresh.
        fake_home = os.path.join(scratch, "home")
        vori_home = os.path.join(scratch, "vori")
        os.makedirs(fake_home)
        os.environ["HOME"] = fake_home
        os.environ["VORI_HOME"] = vori_home
        legal = _write_legal(scratch)
        instrument_lock()

        from vori.onboarding import record
        from vori.state import schema as state_schema
        from vori.storage import defaults

        try:
            import yaml

            # ── first boot ───────────────────────────────────────────────
            print("first boot, nothing on disk")
            sess, client, hello = boot(vori_home, "first")
            if client is None or hello is None:
                check(False, "first boot: hello arrived")
                return 1

            root = hello.get("root") or {}
            state = hello.get("state") or {}
            missing = [n for n in state_schema.SLICES if n not in root]
            check(not missing,
                  "hello carries every slice — no screen opens onto undefined",
                  f"missing {missing}")
            # Sent, not necessarily carried: a slice too big to ride inside
            # the hello is named in `follows` and arrives as patches on the
            # same ordered channel immediately behind it (`server.py`'s own
            # comment on the key). Since PART_MAX came down to 8 KB
            # (0bb7e941) `extensions` is one of those, so asserting every
            # slice is INSIDE the hello would be asserting against the
            # protocol rather than against the screen. What must hold is
            # that no slice is simply absent.
            follows = hello.get("follows") or {}
            unsent = [n for n in state_schema.SLICES
                      if n not in state and n not in follows]
            check(not unsent,
                  "…and a client claiming nothing is sent all of them",
                  f"missing {unsent}")

            session = state.get("session") or {}
            check(session.get("vault", {}).get("status") == "ok",
                  "the vault came up on a home that had none",
                  str(session.get("vault")))
            check(session.get("onboarding", {}).get("step") == "gate",
                  "…and the page is told to show the gate",
                  str(session.get("onboarding", {}).get("step")))
            check(session.get("models_ready") is True,
                  "models_ready is true at once under no_ears",
                  str(session.get("models_ready")))

            prereqs = session.get("onboarding", {}).get("prereqs") or []
            check([r["id"] for r in prereqs] == ["git", "tmux", "cli"],
                  "the three prerequisite rows are published",
                  str([r.get("id") for r in prereqs]))
            check(all(r["blocks_text"] is False for r in prereqs),
                  "…and none of them blocks a text conversation")

            settings_file = (pathlib.Path(vori_home) / "vault" / "settings"
                             / "settings.yaml")
            check(settings_file.exists(), "the vault has a settings file")
            parsed = yaml.safe_load(settings_file.read_text())
            check(parsed not in ({}, None),
                  "…and it is not `{}` (acceptance item 2)", repr(parsed))
            # Every declared key is present: merging the defaults back in
            # would change nothing. Stated this way rather than as equality
            # with `merged({})` because a live boot is allowed to write
            # here — `update_check_seeded` flips the first time the
            # extensions update check registers, which is the marker doing
            # its job, not drift.
            check(parsed == defaults.merged(parsed),
                  "…and every declared default is in it", repr(parsed))
            check(parsed.get("engine", {}).get("platform") == "claude",
                  "…including the engine the registry defaults to",
                  repr(parsed.get("engine")))
            settings_after_first = settings_file.read_text()

            lines = (state.get("conversation") or {}).get("lines") or []
            errors = [ln for ln in lines if ln.get("kind") == "error"]
            check(not errors, "nothing went wrong loudly", str(errors))

            print("\naccepting moves off the gate")
            ack = client.act("onboarding_accept",
                             terms_version=legal["terms"]["version"],
                             terms_sha256=legal["terms"]["sha256"],
                             privacy_version=legal["privacy"]["version"],
                             privacy_sha256=legal["privacy"]["sha256"],
                             reporting_enabled=True,
                             disclosure_version="1")
            check(bool(ack and ack.get("ok")), "the act is acked ok", str(ack))
            patch = client.until(
                lambda m: m.get("type") == "patch" and m.get("slice") == "session"
                and "onboarding" in (m.get("data") or {}),
                timeout=10)
            step = ((patch or {}).get("data") or {}).get("onboarding", {}).get("step")
            check(step == "prereqs",
                  "…and the page is pushed to the prerequisites screen", str(step))
            check(record.load() is not None
                  and record.load().agreement.get("accepted_at") is not None,
                  "the record on disk says so too")
            # …and the other half of the same screen's decision: the ON-5
            # reporting choice is a settings fact, and Settings › Data
            # renders it from the settings slice. Asked by resyncing — a
            # second `have` is the protocol's own "give me everything"
            # (server §5) — rather than by watching for the patch, so the
            # answer is the slice as it stands and not a frame this test
            # might have raced the relay for.
            client.send({"type": "have", "versions": {}})
            resync = client.until(lambda m: m.get("type") == "hello", timeout=10)
            now = ((resync or {}).get("state") or {}).get("settings") or {}
            check(now.get("reporting", {}).get("enabled") is True,
                  "…and the settings slice carries the reporting choice too",
                  str(now.get("reporting")))

            print("\nwalking the rest of the steps")
            for name in ("prereqs", "engine", "import"):
                ack = client.act("onboarding_step", step=name, state="skipped")
                check(bool(ack and ack.get("ok")), f"{name} answered", str(ack))
            ack = client.act("onboarding_step", step="finish", state="done")
            check(bool(ack and ack.get("ok")), "finish answered", str(ack))
            rec = record.load()
            check(rec.completed_at is not None, "the first run is over")

            client.close()
            sess.shutdown()
            release_locks()      # the process exit a real second launch has
            time.sleep(0.5)

            # ── second boot, same home ───────────────────────────────────
            print("\nsecond boot, on the home the first one left")
            sess2, client2, hello2 = boot(vori_home, "second")
            if client2 is None or hello2 is None:
                check(False, "second boot: hello arrived")
                return 1

            state2 = hello2.get("state") or {}
            session2 = state2.get("session") or {}
            check(session2.get("vault", {}).get("status") in ("ok", "recovered"),
                  "the vault opened again", str(session2.get("vault")))
            check(session2.get("onboarding", {}).get("step") == "",
                  "the first run is not shown a second time (ON-44)",
                  str(session2.get("onboarding", {}).get("step")))
            check(session2.get("onboarding", {}).get("steps", {}).get("finish")
                  == "done",
                  "…and the answers were resumed from the record",
                  str(session2.get("onboarding", {}).get("steps")))
            kept = (state2.get("settings") or {}).get("reporting") or {}
            check(kept.get("enabled") is True,
                  "the reporting choice reached the settings slice",
                  str(kept))
            # Not just the boolean: the disclosure it was decided against
            # has to survive with it, or the slice would be right about
            # "on" and silent about what the person was shown.
            check(kept.get("disclosure_version") == "1" and kept.get("decided_at"),
                  "…with the disclosure it was decided against",
                  str(kept))
            check(settings_file.read_text() == settings_after_first,
                  "the settings file is byte-identical after a second boot")

            lines2 = (state2.get("conversation") or {}).get("lines") or []
            check(not [ln for ln in lines2 if ln.get("kind") == "error"],
                  "and nothing went wrong on the way back in",
                  str([ln for ln in lines2 if ln.get("kind") == "error"]))

            client2.close()
            sess2.shutdown()
            release_locks()
            time.sleep(0.5)
        finally:
            os.environ.pop("VORI_LEGAL_JSON", None)
            if real_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = real_home
            if real_vori_home is None:
                os.environ.pop("VORI_HOME", None)
            else:
                os.environ["VORI_HOME"] = real_vori_home

    print(f"\n  {len(FAILS)} failures" if FAILS else "\n  ALL PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
