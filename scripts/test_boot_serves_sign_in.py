#!/usr/bin/env python3
"""A booted session exposes `account.sign_in` — whatever else went wrong.
Two PNGs landed in the notes folder. The memory index read one
as UTF-8 at boot, `_state_register_acts` raised, and because every browser
wiring step shared one `try`, `account.sign_in` was never registered.
Settings said "This server does not support signing in", the Connections
tab showed its signed-out gate, and remote pairing was impossible — behind
a single log line that named neither the step nor the file.

Two real boots over a real websocket, on a scratch home:

  1. with a binary file in the notes folder — the hello's `acts` carry
     `account.sign_in` and the email doors (the page's `useWired` reads
     exactly that list)
  2. with an earlier wiring step forced to raise — sign-in is still
     served, and the notice names the step that failed and where
  3. with the memory index itself forced to raise — the device picker,
     the owner's settings doors and the voice settings, all registered in
     the same step after the index, are still served. 0.3.3 shipped with
     those missing: the page hides the picker when `set_audio_device` is
     not in `acts`.

    python scripts/test_boot_serves_sign_in.py
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import test_fresh_home_boot as fresh  # noqa: E402

check = fresh.check
FAILS = fresh.FAILS

SIGN_IN_ACTS = ("account.sign_in", "account.email_start", "account.email_verify")
# Registered in `_state_register_acts` after the memory index.
AFTER_INDEX_ACTS = ("set_audio_device", "owner_enrol_start", "owner_set_line",
                    "set_voice")
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\xff\xfe"


def _boot_and_read_acts(vori_home: str, label: str) -> set[str] | None:
    sess, client, hello = fresh.boot(vori_home, label)
    try:
        if client is None or hello is None:
            check(False, f"{label}: hello arrived")
            return None
        return set(hello.get("acts") or [])
    finally:
        if client is not None:
            client.close()
        sess.shutdown()
        fresh.release_locks()
        time.sleep(0.5)


def main() -> int:
    print("\n\033[1ma booted session serves sign-in\033[0m\n")
    real_home = os.environ.get("HOME")
    real_vori_home = os.environ.get("VORI_HOME")

    from vori import ui

    notices: list[str] = []
    real_event = ui.event

    def recording_event(kind, text, level=1):
        notices.append(str(text))
        return real_event(kind, text, level)
    ui.event = recording_event

    with tempfile.TemporaryDirectory() as scratch:
        fake_home = os.path.join(scratch, "home")
        vori_home = os.path.join(scratch, "vori")
        os.makedirs(fake_home)
        os.environ["HOME"] = fake_home
        os.environ["VORI_HOME"] = vori_home
        fresh._write_legal(scratch)
        fresh.instrument_lock()
        try:
            print("a PNG in the notes folder")
            notes = os.path.join(vori_home, "notes")
            os.makedirs(notes, exist_ok=True)
            with open(os.path.join(notes, "invite-email.png"), "wb") as f:
                f.write(PNG)
            acts = _boot_and_read_acts(vori_home, "png")
            if acts is not None:
                missing = [a for a in SIGN_IN_ACTS if a not in acts]
                check(not missing, "hello's acts carry the sign-in doors",
                      f"missing {missing}")
                check("memory_search" in acts,
                      "…and the memory acts the PNG used to take down",
                      "memory_search absent")
                missing = [a for a in AFTER_INDEX_ACTS if a not in acts]
                check(not missing,
                      "…and the device picker, owner and voice doors",
                      f"missing {missing}")
            check(not [n for n in notices if "not served" in n
                       or "failed to start" in n],
                  "…and boot reported nothing failed",
                  str([n for n in notices if "not served" in n]))

            print("\nan earlier wiring step raises")
            from vori.session import VoiceSession
            real_register = VoiceSession._state_register_acts

            def boom(self, server):
                raise UnicodeDecodeError("utf-8", b"\x89", 0, 1,
                                         "invalid start byte")
            VoiceSession._state_register_acts = boom
            notices.clear()
            try:
                acts = _boot_and_read_acts(vori_home, "broken-step")
            finally:
                VoiceSession._state_register_acts = real_register
            if acts is not None:
                missing = [a for a in SIGN_IN_ACTS if a not in acts]
                check(not missing,
                      "sign-in is still served when an unrelated step fails",
                      f"missing {missing}")
            named = [n for n in notices if "browser acts not served" in n]
            check(bool(named) and "UnicodeDecodeError" in named[0]
                  and "test_boot_serves_sign_in.py" in named[0],
                  "…and the notice names the step and where it broke",
                  str(named or notices[-5:]))

            print("\nthe memory index raises")
            from vori.state import memmeta
            real_reindex = memmeta.reindex

            def index_boom(kind="memory_changed"):
                raise UnicodeDecodeError("utf-8", b"\x89", 0, 1,
                                         "invalid start byte")
            memmeta.reindex = index_boom
            notices.clear()
            try:
                acts = _boot_and_read_acts(vori_home, "broken-index")
            finally:
                memmeta.reindex = real_reindex
            if acts is not None:
                missing = [a for a in AFTER_INDEX_ACTS + ("memory_search",)
                           if a not in acts]
                check(not missing,
                      "the device picker and owner doors survive the index",
                      f"missing {missing}")
            named = [n for n in notices if "memory index not built" in n]
            check(bool(named) and "UnicodeDecodeError" in named[0],
                  "…and the notice says the index failed",
                  str(named or notices[-5:]))
        finally:
            ui.event = real_event
            os.environ.pop("VORI_LEGAL_JSON", None)
            for key, val in (("HOME", real_home), ("VORI_HOME", real_vori_home)):
                if val is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = val

    print(f"\n  {len(FAILS)} failures" if FAILS else "\n  ALL PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
