"""state/8 — the session writer: mode, transport, model, permission mode.

Unit-style: the real methods run against a duck-typed stub session, so no
audio stack loads. The remote lifecycle wrapper is exercised in the later
integration passes; here we hold the four synchronous doors.

    python scripts/test_state_session.py
"""

from __future__ import annotations

import os
import pathlib
import tempfile
import sys
import threading

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori import permissions, ui  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
from vori.state import runtime  # noqa: E402
from vori.transport import LocalTransport, Transport  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


class StubUI:
    def event(self, *a, **k):
        pass


class StubMouth:
    sink = None
    # `Mouth.output_live`, the liveness half of `_audio_is_local`: this
    # stub's plain leg is always open, which is what every case here
    # assumes. A dead one is test_audio_homecoming.py's business.
    output_live = True
    # modeone: the one flag. `Stub.mode` is a read of this and nothing else,
    # so the stub cannot express a state the real session could not reach.
    muted = False

    def switch_sink(self, sink, wait: float = 2.0):
        self.sink = sink


class StubEars:
    source = None

    def rebind_source(self, s):
        self.source = s

    def set_coupled(self, c):
        self.coupled = c


class Stub:
    """Just enough of a VoiceSession for the methods under test."""

    # Coming home is one routine now, and it is the half of the transport swap
    # that writes this slice — `transport` and `remote` in a single update.
    mode = VoiceSession.mode
    _player_pause = lambda self, reason: None   # pages player: not under test
    _redecide_everywhere = lambda self: 0
    _set_speaker_mute = VoiceSession._set_speaker_mute
    _adopt_mode = VoiceSession._adopt_mode
    _discard_muted_capture = lambda self: None   # unmute flush: not under test here
    _clear_composer_partial = VoiceSession._clear_composer_partial
    _send_mute_ack = VoiceSession._send_mute_ack
    come_home = VoiceSession.come_home
    _improve_local_audio = VoiceSession._improve_local_audio
    _repair_local_audio = VoiceSession._repair_local_audio
    _bind_audio = VoiceSession._bind_audio
    # The debt latch: set when a rebuild leaves the local
    # path torn down, cleared by the next local `_bind_audio` that
    # lands. Nothing here tears a path down except where it says so.
    _local_path_torn = False
    _audio_step = VoiceSession._audio_step
    _audio_is_local = VoiceSession._audio_is_local
    _audio_pointers_local = VoiceSession._audio_pointers_local
    _local_audio_live = VoiceSession._local_audio_live
    _say_home = VoiceSession._say_home
    _QUIET_HOMECOMINGS = VoiceSession._QUIET_HOMECOMINGS
    _local_binding = VoiceSession._local_binding
    _remote_slice = VoiceSession._remote_slice
    _publish_home = VoiceSession._publish_home

    def __init__(self, writer):
        # muting the speaker drops the echo reference — pinned in
        # test_own_echo.py §5, and only a side effect from here
        self._forget_spoken = lambda: None
        self._come_home_lock = threading.Lock()
        self._come_home_settled = threading.Event()
        self._come_home_settled.set()
        # 1: `_bind_audio` is the one
        # writer of the audio path, and this is what it writes under.
        self._audio_lock = threading.Lock()
        self._audio_epoch = 0
        self._audio_key_at_adopt = None
        self.aec = None
        # No browser backend here (browser-audio Step 2) — native only.
        self.coupled = False
        self._active_transport = None
        self._state_session = writer
        self.ui = StubUI()
        self._remote = None
        self.mouth = StubMouth()
        self.ears = StubEars()
        self.bridge = None
        self._turn_active = threading.Event()
        self._shutdown = threading.Event()
        self._pending_restart = None
        self._main_gate = None
        self._pending_consent = None
        import queue
        self._typed_q = queue.Queue()
        # `come_home`/`_repair_local_audio` pause the real watchdog on a
        # successful homecoming; absent here exactly as it is on a real `Session` before
        # `_start_watchdog()` has run.
        self._watchdog = None

    def _on_typed_line(self, text, preempt=True):
        # LocalTransport binds the typed-line DOOR (echo + preempt + enqueue),
        # not the bare queue — see transport.Transport.
        self._typed_q.put(text)

    def _clear_absence_evidence(self):
        pass

    def _on_mode_change(self, mode):
        pass

    def swap_gap(self):
        return True, ""

    def _reprobe_posture(self):
        pass

    def _apply_restart(self, label, value):
        self.applied = (label, value)


def main() -> int:
    print("\n\033[1mthe session writer (state/8)\033[0m\n")
    runtime.reset()
    rt = runtime.get()
    writer = rt.claim("session")
    s = Stub(writer)

    # mode — driven the only way it can be driven, by the speaker
    s._set_speaker_mute(True)
    data, _ = rt.snapshot("session")
    check(data["mic_attention"] == ui.TEXT and data["speaker_muted"]
          and s.mode == ui.TEXT,
          "the speaker off lands in the slice as text mode, both fields")
    s._set_speaker_mute(False)
    data, _ = rt.snapshot("session")
    check(data["mic_attention"] == ui.VOICE and not data["speaker_muted"]
          and s.mode == ui.VOICE,
          "…and back")

    # transport
    remote_t = Transport(source=None, sink=None, text=lambda t: None,
                         display="remote")
    ok = VoiceSession.adopt_transport(s, remote_t)
    data, _ = rt.snapshot("session")
    check(ok and data["transport"] == "remote",
          "a remote transport adoption reaches the slice")
    ok = VoiceSession.adopt_transport(s, LocalTransport(s))
    data, _ = rt.snapshot("session")
    check(ok and data["transport"] == "local", "…and back to local")

    # model / permission-mode through the one door
    CFG.MODEL = ""
    VoiceSession._restart_bridge_for(s, "model", "sonnet", "MODEL")
    data, _ = rt.snapshot("session")
    check(CFG.MODEL == "sonnet" and data["model"] != "",
          f"a model change lands resolved in the slice ({data['model']})")

    # The Ginu mode switches through `_set_permission`, with no restart;
    # it persists the mode, so never into the real file.
    saved_mode_path = CFG.PERMISSION_MODE_PATH
    CFG.PERMISSION_MODE_PATH = os.path.join(tempfile.mkdtemp(),
                                            "permission-mode.json")
    s._state_attention_sync = lambda: None
    CFG.PERMISSION_MODE = "full_auto"
    VoiceSession._set_permission(s, "acceptEdits")
    CFG.PERMISSION_MODE_PATH = saved_mode_path
    data, _ = rt.snapshot("session")
    pdata, _ = rt.snapshot("permissions")
    check(data["permission_mode"] == "edit" and pdata["mode"] == "edit",
          "a permission-mode change reaches both slices via note_mode")

    # a deferred restart (turn in flight) still records the setting
    s._turn_active.set()
    VoiceSession._restart_bridge_for(s, "model", "opus", "MODEL")
    data, _ = rt.snapshot("session")
    check(CFG.MODEL == "opus" and s._pending_restart == ("model", "opus"),
          "mid-turn the restart defers but the slice already knows")

    # relay design §5.5 / docs/bugs.md #3: _remote_slice reads token_burned
    # and relay_health off the controller, guarded — a controller that
    # doesn't have them (or raises) must never crash the write, only ever
    # fall back to the defaults.
    class FakeRemote:
        indicator_value = ""
        token_burned = False
        relay_health = None
        audio_only_active = False
        display_active = False

        def indicator(self):
            return self.indicator_value

        def _remaining_seconds(self):
            return 0

    burned = FakeRemote()
    burned.token_burned = True
    slice_ = s._remote_slice(remote=burned)
    check(slice_["state"] == "burned",
          "a burned controller publishes state: burned, not off")

    degraded = FakeRemote()
    degraded.relay_health = {"state": "degraded", "reason": "disk low"}
    slice_ = s._remote_slice(remote=degraded)
    check(slice_["relay_health"] == {"state": "degraded", "reason": "disk low"},
          "relay_health rides the slice unchanged when the controller has one")

    class RaisingRemote(FakeRemote):
        @property
        def relay_health(self):
            raise RuntimeError("boom")

    slice_ = s._remote_slice(remote=RaisingRemote())
    check(slice_["relay_health"] == {"state": "unchecked", "reason": None},
          "a controller that raises on relay_health falls back to unchecked, never crashes the write")

    CFG.STATE_STORE = False
    CFG.MODEL = ""
    CFG.PERMISSION_MODE = "bypassPermissions"
    runtime.reset()
    permissions._state_writer = None

    n = 10
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
