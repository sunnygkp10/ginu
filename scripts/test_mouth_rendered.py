"""Pre-rendered narration plays through the mouth exactly like live speech
(htmlpad-design §14, tasks 3A.1 to 3A.3).

A recorded explainer is Ginu speaking, not a video: its sentences are
synthesised ahead of time and then handed to `Mouth.say_rendered`, which
puts them on the same play queue `_synth_loop` feeds. Everything that
listens to the mouth (karaoke, barge-in, salvage, the echo reference, the
remote sink) therefore treats them the same as a sentence said live.

Driven against a fake sink on the speaker leg, so no audio device is
needed.

    python scripts/test_mouth_rendered.py
"""

from __future__ import annotations

import pathlib
import sys
import threading
import time

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402
from vori.inference import roles  # noqa: E402
from vori.mouth import Mouth  # noqa: E402

FAILS: list[str] = []
N = 0
RATE = CFG.TTS_SAMPLE_RATE


def check(ok: bool, what: str, detail: str = "") -> None:
    global N
    N += 1
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)
        if detail:
            print(f"      {detail}")


class Sink:
    """Stands in for the AEC helper / remote transport: records what it is
    handed, in order."""

    def __init__(self, chunked: bool = False) -> None:
        self.chunked_duck = chunked
        self.items: list[np.ndarray] = []
        self.flushes = 0

    def play(self, audio: np.ndarray) -> None:
        self.items.append(np.array(audio, copy=True))

    def flush(self) -> None:
        self.flushes += 1


class FakeTTS:
    """A deterministic, non-silent voice: a tone whose pitch comes from the
    text, with one timed word per 0.1 s. Non-silent on purpose — comparing
    two buffers of zeros sample for sample proves nothing."""

    id = "fake"
    device = "cpu"
    has_word_timing = True

    def __init__(self, seconds: float = 0.2) -> None:
        self.seconds = seconds

    def synthesise(self, text: str, voice: str, speed: float):
        n = int(self.seconds * RATE)
        f = 180.0 + (sum(map(ord, text)) % 200)
        audio = (0.4 * np.sin(2 * np.pi * f * np.arange(n) / RATE)).astype(np.float32)
        words = [roles.WordTiming(w, i * 0.1, (i + 1) * 0.1)
                 for i, w in enumerate(text.split()[: max(1, int(self.seconds * 10))])]
        yield roles.Synthesis(audio=audio, sample_rate=RATE, words=words)


class Log:
    def __init__(self) -> None:
        self.events: list[tuple] = []
        self.ended = threading.Event()
        self.lock = threading.Lock()

    def start(self, text, cues=None):
        with self.lock:
            self.events.append(("start", text, cues))

    def end(self, text, played):
        with self.lock:
            self.events.append(("end", text, played))
        self.ended.set()

    def ends(self) -> list[tuple]:
        with self.lock:
            return [e for e in self.events if e[0] == "end"]


def speaker_mouth(chunked: bool = False, tts=None) -> tuple[Mouth, Sink, Log, list]:
    """A mouth on the speaker leg with a fake sink, play loop running."""
    sink = Sink(chunked)
    m = Mouth(sink=sink)
    log = Log()
    m.on_item_start = log.start
    m.on_item_end = log.end
    threads = [threading.Thread(target=m._play_loop_aec, daemon=True)]
    if tts is not None:
        m._tts = tts
        threads.append(threading.Thread(target=m._synth_loop, daemon=True))
    for t in threads:
        t.start()
    return m, sink, log, threads


def shut(m: Mouth, threads: list) -> None:
    m._closed = True
    m._audio_q.put(None)
    m._text_q.put(None)
    for t in threads:
        t.join(timeout=3)


def wait_for(cond, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def tone(seconds: float, level: float) -> np.ndarray:
    return np.full(int(seconds * RATE), level, dtype=np.float32)


# -- 3A.1 ------------------------------------------------------------------

def case_one_item() -> None:
    print("\n\033[1msay_rendered: one item is announced and finished\033[0m\n")
    m, sink, log, threads = speaker_mouth()
    audio = tone(0.3, 0.2)
    cues = [(0.0, 3), (0.1, 9), (0.2, 14)]
    m.say_rendered("One rendered.", audio, cues)
    check(m.first_text_queued_at is not None,
          "queueing stamps first_text_queued_at, as say_now does")
    check(wait_for(lambda: len(log.ends()) == 1), "on_item_end fires once")
    shut(m, threads)
    starts = [e for e in log.events if e[0] == "start"]
    check(starts == [("start", "One rendered.", cues)],
          "on_item_start(text, cues) carries the text and the word clock",
          repr(starts))
    end = log.ends()[0]
    check(end[1] == "One rendered." and abs(end[2] - 0.3) < 1e-6,
          "on_item_end(text, played) reports the whole length",
          repr(end))
    check(log.events[0][0] == "start" and log.events[-1][0] == "end",
          "start comes before end")
    check(len(sink.items) == 1 and np.array_equal(sink.items[0], audio),
          "the sink got the buffer untouched (no second normalisation)")
    check(not m._labels and not m._cues, "no label or cue left behind")


def case_no_cues() -> None:
    print("\n\033[1msay_rendered: no word clock\033[0m\n")
    m, _, log, threads = speaker_mouth()
    m.say_rendered("Unclocked.", tone(0.1, 0.1), [])
    check(wait_for(lambda: len(log.ends()) == 1), "plays")
    shut(m, threads)
    check(log.events[0] == ("start", "Unclocked.", None),
          "an empty clock announces as None, like an unclocked live sentence",
          repr(log.events[0]))


def case_order_and_live_after() -> None:
    print("\n\033[1msay_rendered: order, and a live say() after it\033[0m\n")
    m, sink, log, threads = speaker_mouth(tts=FakeTTS(0.1))
    texts = ["First rendered.", "Second rendered.", "Third rendered."]
    for i, t in enumerate(texts):
        m.say_rendered(t, tone(0.15, 0.1 * (i + 1)), [(0.0, len(t))])
    m.say("Live after.")
    check(wait_for(lambda: len(log.ends()) == 4), "four items finish")
    shut(m, threads)
    order = [e[1] for e in log.events if e[0] == "start"]
    check(order == texts + ["Live after."],
          "three rendered items play in order, then the live one",
          repr(order))
    levels = [round(float(a[0]), 3) for a in sink.items[:3]]
    check(levels == [0.1, 0.2, 0.3], "...and the sink heard them in that order",
          repr(levels))


def case_same_buffer_twice() -> None:
    print("\n\033[1msay_rendered: the same buffer handed in twice\033[0m\n")
    m, _, log, threads = speaker_mouth()
    audio = tone(0.1, 0.2)
    m.say_rendered("Again.", audio, [(0.0, 6)])
    m.say_rendered("Again.", audio, [(0.0, 6)])
    check(wait_for(lambda: len(log.ends()) == 2),
          "both plays are announced and finished (labels keyed per queued item)",
          repr(log.events))
    shut(m, threads)


def case_stop_mid_item() -> None:
    print("\n\033[1msay_rendered: stop() mid-item\033[0m\n")
    m, _, log, threads = speaker_mouth()
    m.say_rendered("Long rendered.", tone(1.0, 0.2), [(0.0, 4), (0.5, 14)])
    m.say_rendered("Never heard.", tone(0.5, 0.2), [(0.0, 5)])
    check(wait_for(lambda: m._playing is not None), "the first item starts")
    time.sleep(0.3)
    m.stop()
    check(wait_for(lambda: len(log.ends()) == 1), "the cut item is finished")
    time.sleep(0.2)
    shut(m, threads)
    end = log.ends()[0]
    check(end[1] == "Long rendered." and 0.0 < end[2] < 1.0,
          "on_item_end reports played less than the length",
          repr(end))
    check(not m._labels and not m._cues,
          "stop() clears the labels and cues of what it dropped",
          f"labels={m._labels} cues={m._cues}")
    check(all(e[1] != "Never heard." for e in log.events),
          "the dropped item is never announced")


# -- 3A.2 ------------------------------------------------------------------

def what_synth_loop_queues(tts, text: str) -> tuple[np.ndarray, list]:
    """Run the real synth loop on `text` and take back what it queued."""
    m = Mouth(sink=Sink())
    m._tts = tts
    th = threading.Thread(target=m._synth_loop, daemon=True)
    th.start()
    m.say(text)
    ok = wait_for(lambda: not m._audio_q.empty())
    audio = m._audio_q.get_nowait() if ok else np.zeros(0, dtype=np.float32)
    cues = m._cues.get(id(audio), [])
    m._closed = True
    m._text_q.put(None)
    th.join(timeout=3)
    return audio, cues


def case_render_matches_synth_loop() -> None:
    print("\n\033[1mrender_sentence: the same audio and clock _synth_loop queues\033[0m\n")
    from vori.inference.backends.fixture import FixureTextToSpeech

    text = "Here is the first of the risks we found today."
    for name, tts in (("fixture backend", FixureTextToSpeech()),
                      ("non-silent fake", FakeTTS(0.6))):
        want_audio, want_cues = what_synth_loop_queues(tts, text)
        m = Mouth(sink=Sink())
        m._tts = tts
        got = m.render_sentence(text)
        check(got is not None, f"{name}: renders")
        if got is None:
            continue
        audio, cues = got
        check(len(want_audio) > 0 and audio.dtype == want_audio.dtype
              and np.array_equal(audio, want_audio),
              f"{name}: audio equal sample for sample",
              f"len {len(audio)} vs {len(want_audio)}")
        check(cues == want_cues and len(cues) > 0,
              f"{name}: cues identical", f"{cues[:3]} vs {want_cues[:3]}")
        check(m._audio_q.empty() and m._text_q.empty() and not m._labels,
              f"{name}: nothing queued, nothing labelled")
    raw = next(FakeTTS(0.6).synthesise(text, "", 1.0)).audio
    check(not np.array_equal(raw, got[0]) if got else False,
          "the comparison is not vacuous: normalisation changed the fake's audio")


def case_render_refuses() -> None:
    print("\n\033[1mrender_sentence: closed or no backend\033[0m\n")
    m = Mouth(sink=Sink())
    check(m.render_sentence("Anything.") is None, "no backend: None")
    m._tts = FakeTTS()
    m._closed = True
    check(m.render_sentence("Anything.") is None, "closed: None")


def case_render_beside_live() -> None:
    print("\n\033[1mrender_sentence: on a second thread while the mouth speaks\033[0m\n")
    m, _, log, threads = speaker_mouth(tts=FakeTTS(0.05))
    errors: list[BaseException] = []
    rendered: list = []

    def renderer() -> None:
        try:
            for i in range(40):
                rendered.append(m.render_sentence(f"Rendered sentence number {i}."))
        except BaseException as e:      # noqa: BLE001 — the test reports it
            errors.append(e)

    th = threading.Thread(target=renderer)
    th.start()
    live = [f"Live sentence {i}." for i in range(10)]
    for t in live:
        m.say(t)
    th.join(timeout=10)
    check(wait_for(lambda: len(log.ends()) == len(live)), "the live reply finishes")
    shut(m, threads)
    check(not errors, "forty renders raise nothing", repr(errors[:1]))
    check(len(rendered) == 40 and all(r is not None for r in rendered),
          "...and all forty come back")
    order = [e[1] for e in log.events if e[0] == "start"]
    check(order == live, "the live reply is spoken whole and in order, nothing rendered leaks in",
          repr(order))


# -- 3A.3 ------------------------------------------------------------------

def case_overrun_per_leg() -> None:
    print("\n\033[1mcut_overrun_s: per leg\033[0m\n")
    import vori.mouth as mouth_mod

    check(Mouth(sink=None).cut_overrun_s == 0.0, "plain leg (no sink): 0.0")
    CFG.DUCK_IN_SPEAKER_MODE = False
    m = Mouth(sink=Sink(chunked=False))
    check(not m._chunked_speaker_leg and m.cut_overrun_s == 0.0,
          "speaker leg, sink without chunked_duck (whole sentence): 0.0")
    m = Mouth(sink=Sink(chunked=True))
    check(m._chunked_speaker_leg and m.cut_overrun_s == mouth_mod._CHUNK_LEAD_S == 0.25,
          "speaker leg, sink with chunked_duck: the chunked lead, 0.25")
    m = Mouth(sink=None)
    m.muted = True
    check(m.cut_overrun_s == 0.0, "plain leg muted: still 0.0")


class TimedSink(Sink):
    def __init__(self) -> None:
        super().__init__(chunked=True)
        self.pushes: list[tuple[float, int]] = []

    def play(self, audio: np.ndarray) -> None:
        self.pushes.append((time.monotonic(), len(audio)))


def most_ahead(lead: float) -> float:
    """Run the chunked leg with `_CHUNK_LEAD_S = lead`; how far ahead of real
    time did the pushed audio ever get?"""
    import vori.mouth as mouth_mod

    saved = mouth_mod._CHUNK_LEAD_S
    mouth_mod._CHUNK_LEAD_S = lead
    try:
        sink = TimedSink()
        m = Mouth(sink=sink)
        m._push_chunked(tone(1.0, 0.1))
    finally:
        mouth_mod._CHUNK_LEAD_S = saved
    t0 = sink.pushes[0][0]
    pushed, worst = 0.0, 0.0
    for t, n in sink.pushes:
        pushed += n / RATE
        worst = max(worst, pushed - (t - t0))
    return worst


def case_overrun_is_the_real_lead() -> None:
    print("\n\033[1mcut_overrun_s: is the lead _push_chunked actually keeps\033[0m\n")
    chunk = max(1024, int(RATE * 0.1)) / RATE
    for lead in (0.05, 0.25):
        worst = most_ahead(lead)
        check(lead + chunk - 0.08 <= worst <= lead + chunk + 0.03,
              f"lead {lead}: pushed audio runs at most lead + one chunk ahead",
              f"worst {worst:.3f} s ahead, chunk {chunk:.3f} s")


def case_recording_player_marks() -> None:
    """The real RecordingPlayer against a real Mouth: it hands each sentence
    over with its timed page marks. say_rendered once took no marks, so the
    first play raised TypeError on the conversation loop."""
    print("\n\033[1msay_rendered: the recording player's call, with marks\033[0m\n")
    from vori.pages.player import RecordingPlayer
    m, _, _, threads = speaker_mouth()
    started: list[tuple] = []
    ended = threading.Event()
    m.on_item_start = lambda text, cues=None, marks=None: started.append(
        (text, cues, marks))
    m.on_item_end = lambda text, played, *a: ended.set()
    sec = 0.3
    pcm = tone(sec, 0.2)
    tl = {"rate": RATE, "duration": sec, "sentences": [
        {"text": "One.", "s0": 0, "s1": len(pcm),
         "cues": [[0.0, 4]], "marks": [[0.1, "intro"]]}]}
    p = RecordingPlayer(m)
    p.load(pcm, tl, id="p-x", version=1, title="t")
    try:
        ok, why = p.play()
    except TypeError as e:
        ok, why = False, repr(e)
    check(ok, "play() hands the sentence to the mouth without raising", why)
    check(wait_for(ended.is_set), "the sentence plays through")
    shut(m, threads)
    check(started and started[0][2] == [(0.1, "intro")],
          "the mark reaches on_item_start", repr(started))
    check(not m._marks, "no mark left behind")


def main() -> int:
    CFG.DUCK_ON_BARGE_IN = True
    CFG.DUCK_ON_WASAPI = True
    CFG.DUCK_IN_SPEAKER_MODE = False

    case_one_item()
    case_no_cues()
    case_order_and_live_after()
    case_same_buffer_twice()
    case_stop_mid_item()
    case_render_matches_synth_loop()
    case_render_refuses()
    case_render_beside_live()
    case_overrun_per_leg()
    case_overrun_is_the_real_lead()
    case_recording_player_marks()

    print(f"\n  {N - len(FAILS)}/{N} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


def test_mouth_rendered() -> None:
    """For `pytest scripts/test_mouth_rendered.py`."""
    assert main() == 0, FAILS


if __name__ == "__main__":
    sys.exit(main())
