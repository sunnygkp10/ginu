#!/usr/bin/env python3
"""B6: the plain legs open the pair in use, hermetically (fake `sounddevice`,
fake `devices.in_use`).

  - a chosen output resolves to the PortAudio row with exactly that name
  - duplicate (or missing) names fall back to the default and log
  - nothing chosen passes the same `device=` as before B6
  - the input open path (`Ears._open_plain_stream`) carries the choice, and
    its failure log names what was attempted

Run:  python scripts/test_plain_leg_choice.py
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def row(name, i, o):
    return {"name": name, "max_input_channels": i, "max_output_channels": o}


class FakeSD:
    def __init__(self, rows):
        self.rows = rows

    def query_devices(self, *a):
        return list(self.rows)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        from vori import devices
        from vori.config import CFG
        from vori.ears import Ears
        from vori.platform import legacy_audio_index as lai
        from vori.platform.services import DeviceRef, DevicePair

        rows = [row("MacBook Mic", 1, 0), row("MacBook Speakers", 0, 2),
                row("Desk DAC", 0, 2), row("Twin", 0, 2), row("Twin", 0, 2),
                row("Headset", 1, 2)]
        lai.import_sounddevice = lambda: FakeSD(rows)
        lai._on_linux = lambda: False   # this file drives the PortAudio-index route
        logged = []
        import vori.remote.log as rlog
        rlog.event = lambda name, **kw: logged.append((name, kw))

        def use(inp=None, out=None, in_src="system", out_src="system"):
            ref = lambda n: DeviceRef(id="uid-" + n, name=n) if n else None
            return devices.InUse(pair=DevicePair(input=ref(inp), output=ref(out)),
                                 input_source=in_src, output_source=out_src)

        print("index_for_name")
        check("exact name + direction", lai.index_for_name("Desk DAC", False) == 2)
        check("wrong direction is no match", lai.index_for_name("MacBook Mic", False) is None)
        check("duplicates refuse", lai.index_for_name("Twin", False) is None)
        check("substring never matches", lai.index_for_name("Desk", False) is None)

        print("leg_spec")
        devices.in_use = lambda *a, **k: use(out="Desk DAC", out_src="chosen")
        check("chosen output -> its index", lai.leg_spec("", False)[0] == "2")
        check("attempted names the device", "Desk DAC" in lai.leg_spec("", False)[1])
        devices.in_use = lambda *a, **k: use(out="Twin", out_src="chosen")
        logged.clear()
        check("duplicate names fall back to the system spec",
              lai.leg_spec("sysspec", False) == ("sysspec", "sysspec"))
        check("...and log device_choice_unresolved",
              [n for n, _ in logged] == ["device_choice_unresolved"], repr(logged))
        devices.in_use = lambda *a, **k: use(out="Desk DAC", out_src="fallback")
        check("fallback source is left alone",
              lai.leg_spec("x", False) == ("x", "x"))
        devices.in_use = lambda *a, **k: use(out="Desk DAC")
        check("system leg: spec untouched, nothing logged",
              lai.leg_spec("", False) == ("", "") )
        devices.in_use = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x"))
        check("in_use raising degrades to the system spec",
              lai.leg_spec("s", True) == ("s", "s"))

        print("Ears._open_plain_stream")
        CFG.LOCAL_AUDIO = True
        calls = []

        class S:
            def start(self): pass

        def fake_open(**kw):
            calls.append(kw["device"])
            return S()

        lai.open_input_stream = fake_open
        devices.in_use = lambda *a, **k: use(inp="Headset", in_src="chosen")
        e = Ears(on_utterance=lambda u: None)
        check("opens", e._open_plain_stream())
        check("chosen input opens the matching index", calls == [5], repr(calls))

        devices.in_use = lambda *a, **k: use(inp="MacBook Mic")
        calls.clear()
        e._open_plain_stream()
        before = None  # what resolve_device(CFG.INPUT_DEVICE ...) gave pre-B6
        from vori.config import resolve_device
        before = resolve_device(CFG.INPUT_DEVICE, want_input=True, fallback=True)
        check("nothing chosen passes the pre-B6 device= argument",
              calls == [before], f"{calls} vs {before}")

        def boom(**kw):
            raise RuntimeError("nope")
        lai.open_input_stream = boom
        devices.in_use = lambda *a, **k: use(inp="Headset", in_src="chosen")
        logged.clear()
        e._open_plain_stream()
        fails = [kw for n, kw in logged if n == "input_open_failed"]
        check("input_open_failed names the attempted device",
              fails and "Headset" in fails[0]["device"], repr(logged))
    print("\nFAILED" if FAILED else "\nall ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
