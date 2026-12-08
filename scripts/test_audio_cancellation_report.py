#!/usr/bin/env python3
"""T2.9 — `cancellation()` becomes the four-state report, and the fallback
gets a name.

Design §2.11.5, §2.11.2; FR-27, FR-30; NFR-8. Three things, proven against
fixtures because neither a running AEC helper nor non-Mac hardware can be
assumed:

1. `Cancellation.__str__` renders exactly the four named states —
   `active`, `inactive (<reason>)`, `unverified`, `absent: <reason>` —
   never a boolean.
2. `VoiceSession._bind_audio` (the single writer of `_active_transport`,
   §4.1) tells the local unit when a transport has taken the sink, and the
   unit's `cancellation()` reports `inactive (remote sink adopted)`, not
   `absent` — the one behaviour change in §2.11.2.
3. `VoiceSession._start_aec`, forced into "nothing passed self-check" by a
   fixture selector, reports the declared fallback sentence — not the old
   QUIET-only log line — and writes it to `machinepen.note_audio_health`,
   which is what the Settings audio row and `MachineSlice.audio_health`
   both read.

Run:  python scripts/test_audio_cancellation_report.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-audiocancel-"), "home")

from vori import ui  # noqa: E402
from vori.capability import Absent, Selection  # noqa: E402
from vori.platform import services as platform_services  # noqa: E402
from vori.platform import select as platform_select  # noqa: E402
from vori.platform.audio import Cancellation, FALLBACK_MESSAGE  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
from vori.state import machinepen  # noqa: E402
from vori.transport import LocalTransport, Transport  # noqa: E402

GREEN, RED, OFF = "\033[32m", "\033[31m", "\033[0m"
_fails: list[str] = []


def ok(msg: str) -> None:
    print(f"  {GREEN}ok{OFF}  {msg}")


def bad(msg: str) -> None:
    _fails.append(msg)
    print(f"  {RED}FAIL{OFF}  {msg}")


def check(cond: bool, good: str, wrong: str) -> None:
    (ok if cond else bad)(good if cond else wrong)


# -- capture what `machinepen.note_audio_health` is told ---------------------

_health_calls: list[tuple[str, str]] = []


def _fake_note_audio_health(component: str, verdict: str) -> None:
    _health_calls.append((component, verdict))


machinepen.note_audio_health = _fake_note_audio_health  # type: ignore[assignment]


# =============================================================================
# 1. Cancellation.__str__ — the four named states, never a boolean
# =============================================================================
print("1. cancellation() renders one of four named states\n")

check(str(Cancellation("active")) == "active",
      "active renders bare", "active did not render bare")
check(str(Cancellation("inactive", "remote sink adopted"))
      == "inactive (remote sink adopted)",
      "inactive carries its reason in parens",
      "inactive did not render 'inactive (remote sink adopted)'")
check(str(Cancellation("unverified")) == "unverified",
      "unverified renders bare", "unverified did not render bare")
check(str(Cancellation("absent", "the audio helper is not running"))
      == "absent: the audio helper is not running",
      "absent renders 'absent: <reason>', matching capability.Absent",
      "absent did not render 'absent: <reason>'")
for c in (Cancellation("active"), Cancellation("inactive", "x"),
         Cancellation("unverified"), Cancellation("absent", "x")):
    check(not isinstance(str(c), bool), f"{c.state} is a string, never a bool",
          f"{c.state} rendered as a bool")


# -- the real Mac implementation, not just a fixture -------------------------
print("\n1b. coreaudio_vpio.cancellation() itself, on this Mac, no helper needed\n")

import sys as _sys  # noqa: E402

if _sys.platform == "darwin":
    from types import SimpleNamespace  # noqa: E402

    from vori.platform.darwin.audio import coreaudio_vpio  # noqa: E402

    dev = coreaudio_vpio()
    check(dev.cancellation().state == "absent",
          "never started: absent, with a reason",
          f"never started read {dev.cancellation()!r}")

    dev.proc = SimpleNamespace(poll=lambda: None)  # 'alive' without a real helper
    check(dev.cancellation().state == "unverified",
          "alive but never self-checked: unverified",
          f"alive-unchecked read {dev.cancellation()!r}")

    dev._last_check = (True, "capture live (peak 0.01, probe 0.1x floor, +21 dB)")
    dev._erle_db = 21.0
    check(str(dev.cancellation()) == "active",
          "self-checked and cancelling: active",
          f"self-checked-ok read {dev.cancellation()!r}")

    dev.note_sink_adopted(True)
    check(str(dev.cancellation()) == "inactive (remote sink adopted)",
          "a transport took the sink: inactive (remote sink adopted), on the "
          "real implementation — not a fixture standing in for it",
          f"the real implementation read {dev.cancellation()!r} under a "
          "remote sink instead of the declared state")
    check(dev.cancellation().state != "absent",
          "...and specifically not absent, even though the helper is 'alive' "
          "and would otherwise say something else entirely",
          "the real implementation read absent under a remote sink")

    dev.note_sink_adopted(False)
    check(str(dev.cancellation()) == "active",
          "sink returned home: back to the unit's own verdict",
          f"after the sink returned, the unit read {dev.cancellation()!r}")
else:
    print("  (skipped — coreaudio_vpio is darwin-only)")


# =============================================================================
# 2. A remote sink adopted: the local unit reports inactive, not absent
# =============================================================================
print("\n2. adopt_transport's remote sink: inactive, never absent\n")


class FakeAudioDevice:
    """Stands in for `coreaudio_vpio` — same two members `_bind_audio`
    touches, nothing else, so this exercises the session's wiring rather
    than the Mac helper's subprocess."""

    id = "fixture_audio"

    def __init__(self) -> None:
        self.sink_calls: list[bool] = []
        self._adopted = False

    def note_sink_adopted(self, adopted: bool) -> None:
        self.sink_calls.append(adopted)
        self._adopted = adopted

    def cancellation(self) -> Cancellation:
        if self._adopted:
            return Cancellation("inactive", "remote sink adopted")
        # Without the fix this is what a live-but-unfed helper would still
        # say — stale "active" from before the sink moved, or worse,
        # "absent" once something eventually notices nothing is alive.
        # Neither is FR-27's answer; the session must tell it explicitly.
        return Cancellation("active", erle_db=21.0)


class FakeMouth:
    def __init__(self) -> None:
        self.sink: object = None

    def switch_sink(self, sink, wait: float = 2.0) -> bool:
        self.sink = sink
        return True


class FakeEars:
    def __init__(self) -> None:
        self.source: object = None

    def rebind_source(self, source) -> bool:
        self.source = source
        return True

    def set_coupled(self, coupled: bool) -> None:
        pass


def remote_transport() -> Transport:
    return Transport(source=object(), sink=object(), text=lambda t: None,
                     display="remote")


class Stub:
    """A session as `_bind_audio` sees it, and nothing else — the real,
    unbound method runs against it directly (same shape as
    `scripts/test_transport_swap.py`'s `Stub`)."""

    _bind_audio = VoiceSession._bind_audio
    # The debt latch: set when a rebuild leaves the local
    # path torn down, cleared by the next local `_bind_audio` that
    # lands. Nothing here tears a path down except where it says so.
    _local_path_torn = False
    _audio_step = VoiceSession._audio_step
    _settle_audio_step = VoiceSession._settle_audio_step
    _local_binding = VoiceSession._local_binding

    def __init__(self, aec: FakeAudioDevice | None) -> None:
        self.aec = aec
        self.coupled = False
        self._audio_lock = threading.Lock()
        self._audio_epoch = 0
        self.mouth = FakeMouth()
        self.ears = FakeEars()
        self._active_transport: Transport = LocalTransport(self)  # type: ignore[arg-type]

    def _on_typed_line(self, text: str, preempt: bool = True) -> None:
        pass


_health_calls.clear()
session = Stub(FakeAudioDevice())
fake = session.aec
check(str(fake.cancellation()) == "active",
      "before any transport is adopted, the unit reports active",
      "the fixture did not start active")

ok_bind = session._bind_audio(remote_transport(), reason="adopt")
check(ok_bind, "_bind_audio(remote) reports success",
      "_bind_audio(remote) reported failure")
check(fake.sink_calls == [True],
      "note_sink_adopted(True) was called exactly once",
      f"note_sink_adopted calls were {fake.sink_calls}, expected [True]")
check(str(fake.cancellation()) == "inactive (remote sink adopted)",
      "the local unit now reports inactive (remote sink adopted)",
      f"the local unit reported {fake.cancellation()!r} instead")
check(fake.cancellation().state != "absent",
      "...and never absent — a remote session is not a broken machine",
      "the local unit read absent under a remote transport")
check(_health_calls[-1] == ("fixture_audio", "inactive (remote sink adopted)"),
      "machinepen.note_audio_health got the implementation id and the verdict",
      f"note_audio_health's last call was {_health_calls[-1] if _health_calls else None}")

ok_home = session._bind_audio(LocalTransport(session), reason="come_home")  # type: ignore[arg-type]
check(ok_home, "_bind_audio(local) reports success",
      "_bind_audio(local) reported failure")
check(fake.sink_calls == [True, False],
      "coming home tells the unit it owns the sink again",
      f"note_sink_adopted calls were {fake.sink_calls}, expected [True, False]")
check(str(fake.cancellation()) == "active",
      "back home, the unit's own verdict is trusted again",
      f"back home the unit still reported {fake.cancellation()!r}")


# =============================================================================
# 3. Nothing passed self-check: the fallback gets a name, in three places
# =============================================================================
print("\n3. the declared fallback — not a QUIET log line\n")


class FakeUI:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, int]] = []

    def event(self, kind: str, text: str, level: int = 1) -> None:
        self.events.append((kind, text, level))


class FakeStage:
    def __init__(self) -> None:
        self.failed_with: str | None = None

    def fail(self, text: str) -> None:
        self.failed_with = text


fake_ui = FakeUI()
ui.attach(fake_ui)  # type: ignore[arg-type]

_health_calls.clear()
reason = ("echo canceller is not engaging — probe returned 214x over the "
          "room floor (limit 6x)")
platform_select.reselect = lambda service: Selection(  # type: ignore[assignment]
    platform_services.AUDIO, Absent(platform_services.AUDIO, reason))

stage = FakeStage()
result = VoiceSession._start_aec(None, stage=stage)  # type: ignore[arg-type]

check(result is None, "_start_aec returns None — no speaker mode",
      "_start_aec did not return None")
check(stage.failed_with == FALLBACK_MESSAGE,
      "the startup stage carries the exact declared sentence",
      f"the stage got {stage.failed_with!r} instead of the declared sentence")
check(any(reason in text for _, text, _ in fake_ui.events),
      "...and the detail behind it (every candidate tried, and why) stays visible",
      "the candidate-tried detail was dropped")

# The mid-session path (no `stage`): the sentence goes through `ui.event`
# instead — same fixture selector, called again with `stage=None`.
_health_calls.clear()
fake_ui.events.clear()
result_mid = VoiceSession._start_aec(None, stage=None)  # type: ignore[arg-type]
check(result_mid is None, "the mid-session path also returns None",
      "the mid-session path did not return None")
check(any(FALLBACK_MESSAGE in text for _, text, _ in fake_ui.events),
      "...and the declared sentence reaches ui.event when there is no stage",
      "the declared sentence never reached ui.event at all")
check(_health_calls == [("audio", FALLBACK_MESSAGE)],
      "MachineSlice.audio_health gets ('audio', <declared sentence>) — "
      "what the Settings audio row reads",
      f"note_audio_health calls were {_health_calls}, expected the declared sentence")
check(FALLBACK_MESSAGE != "falling back to earphones mode.",
      "...and it is the FR-30 sentence, not the old vaguer one",
      "the fallback text regressed to the old wording")


# -- the success path still writes a verdict, not silence -------------------

class FakeSuccessDevice:
    id = "fixture_ok"

    def cancellation(self) -> Cancellation:
        return Cancellation("active", erle_db=19.5)


_health_calls.clear()
fake_ui.events.clear()
platform_select.reselect = lambda service: Selection(  # type: ignore[assignment]
    platform_services.AUDIO, FakeSuccessDevice(), id="fixture_ok")
dev = VoiceSession._start_aec(None, stage=None)  # type: ignore[arg-type]
check(dev is not None, "_start_aec returns the live unit on success",
      "_start_aec returned None on a successful selection")
check(_health_calls == [("fixture_ok", "active")],
      "the success path also writes a named verdict, not just a log line",
      f"note_audio_health calls were {_health_calls}")


# =============================================================================
print()
if _fails:
    print(f"  {RED}{len(_fails)} check(s) failed{OFF}")
    sys.exit(1)
print(f"  {GREEN}all checks passed{OFF}")
