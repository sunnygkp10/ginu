"""The Mac half of the recorded explainer (design 14.3): RecordingPlayer.

Feeds a stored recording to the mouth one sentence at a time through
``mouth.say_rendered(text, audio, cues, marks)`` and keeps the recording
clock from the mouth's own ``on_item_start`` / ``on_item_end`` reports.

Imports nothing from ``session.py``: everything it needs from the session
comes in through ``hooks`` (a dict of optional callables):
  publish(snapshot)  called on every change of state or sentence
  position()         seconds into the sentence now playing (the mouth's
                     playback_position), used only to refine ``t``
  gate()             "" when playback may start now, else the reason it may
                     not (paused, landing, text mode, the user holds the floor)
  spoken(text)       a sentence is being handed to the mouth: the session
                     files it in the echo reference
  touch()            a sentence of ours became audible (last-audio stamp)
  log(msg)           diagnostics

The mouth needs: ``say_rendered``, ``stop()``, and ``cut_overrun_s``.

Timeline shape (14.2): ``rate``, ``duration`` and ``sentences``, each with
``s0``/``s1`` sample offsets into ``pcm``, ``text``, ``cues`` ((seconds,
chars said), relative to the sentence) and ``marks`` ((seconds, anchor id)).
"""
from __future__ import annotations

import threading
from collections import deque

import numpy as np

AHEAD = 2           # sentences queued in the mouth beyond the one playing
FADE_S = 0.005      # fade-in on a slice that starts mid-sentence
EPS = 1e-3          # "played the whole sentence" tolerance, seconds

IDLE, PLAYING, PAUSED, INTERRUPTED, ENDED = (
    "idle", "playing", "paused", "interrupted", "ended")


class _Fed:
    """One sentence handed to the mouth."""
    __slots__ = ("i", "text", "start", "length", "started")

    def __init__(self, i, text, start, length):
        self.i, self.text, self.start, self.length = i, text, start, length
        self.started = False


class RecordingPlayer:
    def __init__(self, mouth, hooks=None):
        self._mouth = mouth
        self._hooks = hooks or {}
        self._lock = threading.RLock()
        self._pcm = None
        self._tl = None
        self.state = IDLE
        self.reason = ""
        self.i = 0          # index of the sentence now playing / next to feed
        self.t0 = 0.0       # recording time at which the playing slice began
        self.t = 0.0        # exact position whenever not playing
        self._next = 0      # next sentence to feed
        self._fifo: deque = deque()       # fed, not yet ended, in order
        self._cancelled: deque = deque()  # fed then dropped by our own stop
        self._stopping = False
        self.id, self.version, self.title = "", 0, ""
        self._seq = 0       # moves on every publish
        self._starts = 0    # moves on every start of playback (an epoch)

    # ---- public --------------------------------------------------------
    def load(self, pcm, timeline, id="", version=0, title=""):
        with self._lock:
            self._halt()
            self.id, self.version, self.title = id, int(version), title
            self._pcm = np.asarray(pcm, dtype=np.float32)
            self._tl = timeline
            self.state, self.reason = IDLE, ""
            self.i, self.t0, self.t = 0, 0.0, 0.0
            self._publish()

    def play(self, from_t=None, gate=None):
        """Start (or continue). Returns ``(True, "")`` or ``(False, why)``:
        the gates are the ones `_tour_speak` applies, asked through the
        session's ``gate`` hook (or ``gate``, a callable of the caller's
        own: a button press is not held by the floor), and a refused play
        changes nothing."""
        with self._lock:
            if self._tl is None:
                return False, "no recording loaded"
            why = gate() if gate is not None else self._gate()
            if why:
                return False, why
            start = self.t if from_t is None else from_t
            if from_t is None and self.state == ENDED:
                start = 0.0
            self._halt()
            self._start_at(self._clamp(start))
            return True, ""

    def resume(self, gate=None):
        """Carry on from ``t``. ``gate`` as for ``play``: the session's
        barge resume has run its own quiet test and passes one without the
        floor, which the room's settle time would otherwise hold shut."""
        with self._lock:
            if self.state in (PAUSED, INTERRUPTED):
                return self.play(self.t, gate=gate)
            return False, "nothing to resume"

    def pause(self, reason="paused"):
        with self._lock:
            if self.state != PLAYING:
                return
            self.t = self._position()
            self.state, self.reason = PAUSED, reason
            self._halt()
            self._publish()

    def hold(self, reason="paused by request"):
        """Ginu's ``pause`` on a recording waiting to carry on (14.6,
        3D.5): ``interrupted`` becomes ``paused``, so the gap does not bring
        it back. Same point; play continues from it."""
        with self._lock:
            if self.state != INTERRUPTED:
                return False
            self.state, self.reason = PAUSED, reason
            self._publish()
            return True

    def defer(self, from_t=None):
        """Ginu's ``play`` while its own turn is running: nothing starts over
        the reply. It becomes ``interrupted`` at ``from_t`` (or where it is),
        which the session's gap rule carries on after the reply."""
        with self._lock:
            if self._tl is None:
                return False, "no recording loaded"
            if self.state == PLAYING:
                return True, ""
            start = self.t if from_t is None else from_t
            if from_t is None and self.state == ENDED:
                start = 0.0
            self.t = self._clamp(start)
            self.state, self.reason = INTERRUPTED, "carries on after the reply"
            self._publish()
            return True, ""

    def seek(self, t):
        with self._lock:
            if self._tl is None:
                return
            t = self._clamp(t)
            if self.state == PLAYING:
                self._halt()
                self._start_at(t)
            else:
                self.t = t
                self._publish()

    def stop(self):
        with self._lock:
            if self.state == IDLE:
                return
            self.t = self._position() if self.state == PLAYING else self.t
            self.state, self.reason = IDLE, "stopped"
            self._halt()
            self._publish()

    @property
    def is_playing(self) -> bool:
        return self.state == PLAYING

    @property
    def interrupted(self) -> bool:
        return self.state == INTERRUPTED

    @property
    def starts(self) -> int:
        """Which start of playback this is. The session notes it when its
        barge path cuts a playing recording, so `settle_cut` can tell that
        cut from anything that started since."""
        return self._starts

    def settle_cut(self, starts) -> bool:
        """The session's barge path cut this recording (start ``starts``),
        and no end report came: the cut landed between two sentences, where
        the mouth had nothing in flight to report. Still ``playing`` on the
        same start means exactly that, so it becomes ``interrupted`` at the
        boundary the last finished sentence left. Asked only well after the
        stop, when a late ``on_item_end`` (the plain leg) has long landed."""
        with self._lock:
            if self.state != PLAYING or starts != self._starts:
                return False
            head = self._fifo[0] if self._fifo else None
            self.t = head.start if head is not None and head.started else self.t0
            self._fifo.clear()
            self._cancelled.clear()
            self.state, self.reason = INTERRUPTED, "interrupted"
            self._publish()
            return True

    def loaded(self) -> bool:
        return self._tl is not None

    def chapters(self) -> list:
        return list((self._tl or {}).get("chapters") or [])

    def owns(self, text) -> bool:
        """Is ``text`` the sentence of ours the mouth is about to start?
        Asked by the session's start hook before it routes the line."""
        with self._lock:
            if self.state != PLAYING or self._stopping:
                return False
            head = self._fifo[0] if self._fifo else None
            return head is not None and not head.started and head.text == text

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "id": self.id, "version": self.version, "chapter": self._chapter(),
                "seq": self._seq,
                "state": self.state, "reason": self.reason, "i": self.i,
                "t0": self.t0,
                "t": self._position() if self.state == PLAYING else self.t,
                "duration": float(self._tl["duration"]) if self._tl else 0.0,
            }

    # ---- callbacks, chained by the session ----------------------------
    def on_item_start(self, text, *_):
        with self._lock:
            if self.state != PLAYING or self._stopping:
                return
            head = self._fifo[0] if self._fifo else None
            if head is None or head.started or head.text != text:
                return  # not ours: another speaker's sentence
            head.started = True
            self.i, self.t0 = head.i, head.start
            self._call("touch")
            self._feed()
            self._publish()

    def on_item_end(self, text, played):
        with self._lock:
            # Our own stop's callbacks first: never an interruption.
            if self._stopping or self._cancelled:
                ent = self._cancelled[0] if self._cancelled else None
                if ent is not None and ent.started and ent.text == text:
                    self._cancelled.popleft()
                    if self.state in (PAUSED, IDLE):
                        self.t = self._back_up(ent, played)
                        self._publish()
                    return
                if self._stopping:
                    return
            head = self._fifo[0] if self._fifo else None
            if head is None or not head.started or head.text != text:
                return
            self._fifo.popleft()
            if played >= head.length - EPS:
                self.t0 = head.start + head.length   # between sentences: the gap's position
                if not self._fifo and self._next >= len(self._tl["sentences"]):
                    self.t = float(self._tl["duration"])
                    self.state, self.reason = ENDED, ""
                    self._publish()
                return
            # Ended short and we did not ask: someone else cut it.
            self.t = self._back_up(head, played)
            self._halt()
            self.state, self.reason = INTERRUPTED, "interrupted"
            self._publish()

    # ---- internals ----------------------------------------------------
    def _clamp(self, t):
        return min(max(float(t), 0.0), float(self._tl["duration"]))

    def _back_up(self, ent, played):
        over = float(getattr(self._mouth, "cut_overrun_s", 0.0) or 0.0)
        return ent.start + max(float(played) - over, 0.0)

    def _position(self):
        head = self._fifo[0] if self._fifo else None
        if head is None or not head.started:
            return self.t0
        pos = self._hooks.get("position")
        into = 0.0
        if pos:
            try:
                into = min(max(float(pos()), 0.0), head.length)
            except Exception:
                into = 0.0
        return head.start + into

    def _halt(self):
        """Stop our own playback. The flag goes up first so nothing the
        mouth reports while stopping is read as an interruption."""
        if not (self._fifo or self.state == PLAYING):
            return
        self._stopping = True
        try:
            # Entries that had started may still report their end.
            for ent in self._fifo:
                if ent.started:
                    self._cancelled.append(ent)
            self._fifo.clear()
            try:
                self._mouth.stop()
            except Exception as e:  # never crash on a stop
                self._log(f"player: mouth.stop failed: {e}")
        finally:
            self._stopping = False

    def _start_at(self, t):
        sents = self._tl["sentences"]
        self.t = t
        self._cancelled.clear()
        idx = self._sentence_at(t)
        if idx is None:
            self.t = float(self._tl["duration"])
            self.state, self.reason = ENDED, ""
            self._publish()
            return
        self._next = idx
        self._seek_t = t
        self._starts += 1
        self.state, self.reason = PLAYING, ""
        self.i, self.t0 = idx, max(t, sents[idx]["s0"] / self._tl["rate"])
        for _ in range(AHEAD + 1):
            self._feed()
        self._publish()

    def _sentence_at(self, t):
        rate = self._tl["rate"]
        sample = int(round(t * rate))
        for k, s in enumerate(self._tl["sentences"]):
            if sample < s["s1"]:
                return k
        return None

    def _feed(self):
        """Keep AHEAD unstarted sentences queued in the mouth."""
        unstarted = sum(1 for e in self._fifo if not e.started)
        sents = self._tl["sentences"]
        while unstarted < AHEAD and self._next < len(sents):
            k = self._next
            self._next += 1
            offset = getattr(self, "_seek_t", None)
            self._seek_t = None
            audio, cues, marks, start = self._slice(sents[k], offset)
            if audio.size == 0:
                continue
            rate = self._tl["rate"]
            self._fifo.append(_Fed(k, sents[k]["text"], start, audio.size / rate))
            unstarted += 1
            self._call("spoken", sents[k]["text"])
            self._mouth.say_rendered(sents[k]["text"], audio, cues, marks)

    def _slice(self, s, t):
        """The sentence's audio from recording time ``t`` (whole sentence
        when ``t`` is None or before it). Cues and marks are shifted by the
        same offset; a mid-sentence slice fades in over 5 ms."""
        rate = self._tl["rate"]
        s0, s1 = s["s0"], s["s1"]
        begin = s0 if t is None else min(max(int(round(t * rate)), s0), s1)
        audio = self._pcm[begin:s1].copy()
        off = (begin - s0) / rate
        cues = [list(c) for c in s.get("cues", [])]
        marks = [list(m) for m in s.get("marks", [])]
        if begin > s0:
            n = min(int(FADE_S * rate), audio.size)
            if n:
                audio[:n] *= np.linspace(0.0, 1.0, n, dtype=np.float32)
            prior = [c for c in cues if c[0] <= off]
            cues = [[max(c[0] - off, 0.0), c[1]] for c in cues if c[0] > off]
            if prior:   # keep the word position already reached
                cues.insert(0, [0.0, prior[-1][1]])
            marks = [[m[0] - off, m[1]] for m in marks if m[0] >= off]
        return audio, cues, marks, s0 / rate + off

    def _gate(self):
        fn = self._hooks.get("gate")
        if not fn:
            return ""
        try:
            return fn() or ""
        except Exception as e:      # a broken gate must not stop the user listening
            self._log(f"player: gate failed: {e}")
            return ""

    def _call(self, name, *a):
        fn = self._hooks.get(name)
        if fn:
            try:
                fn(*a)
            except Exception as e:
                self._log(f"player: {name} failed: {e}")

    def _chapter(self):
        """Id of the chapter holding the sentence now playing, or ''."""
        if not self._tl:
            return ""
        try:
            sent = self._tl["sentences"][self.i]
            return sent.get("chapter") or ""
        except (IndexError, KeyError, TypeError):
            return ""

    def _publish(self):
        self._seq += 1
        fn = self._hooks.get("publish")
        if fn:
            try:
                fn(self.snapshot())
            except Exception as e:
                self._log(f"player: publish failed: {e}")

    def _log(self, msg):
        fn = self._hooks.get("log")
        if fn:
            fn(msg)


# ---- the one function behind the verb and the act (3C.4) ------------------

CMDS = ("play", "pause", "seek", "stop", "status")


def resolve_time(player, where) -> float:
    """Seconds, a numeric string, or a chapter id → recording seconds.
    Raises ``ValueError`` naming what it did not understand."""
    if isinstance(where, bool):
        raise ValueError("a time is seconds or a chapter id")
    if isinstance(where, (int, float)):
        return float(where)
    text = str(where).strip()
    try:
        return float(text)
    except ValueError:
        pass
    chapters = player.chapters()
    for c in chapters:
        if c.get("id") == text:
            return float(c["start"])
    ids = ", ".join(str(c.get("id")) for c in chapters) or "none (nothing loaded)"
    raise ValueError(f"no chapter {text[:40]!r} — it has {ids}")


def command(player, req, *, load=None, on_screen=None, gate=None, cut=None,
            defer=False) -> dict:
    """``page player <cmd>`` from either door. ``req``: ``cmd``, and for
    play an optional ``id`` and ``t`` (seconds or chapter id), for seek ``t``.

    ``load(page_id) -> (pcm, timeline, title, version[, resume_at])`` fetches a recording
    (raises with a reason); ``on_screen() -> page id | ""``; ``gate`` is the
    start gate to apply instead of the player's own (the person door passes
    one without the floor test); ``cut()`` is called, after the gate has
    agreed, to silence whatever Ginu is saying — a person-door press only.
    ``defer``: Ginu's play during its own turn — load and place it, but leave
    it ``interrupted`` for the gap after the reply instead of starting it.
    A refusal is ``{"ok": False, "error": …}``; nothing is changed by one."""
    cmd = req.get("cmd")
    if cmd not in CMDS:
        return {"ok": False, "error": f"player wants one of {' | '.join(CMDS)}"}
    try:
        if cmd == "status":
            return _reply(player)
        if cmd == "pause":
            if player.hold("paused by request"):
                return _reply(player)
            if player.state != PLAYING:
                return {"ok": False, "error": f"not playing ({player.state})"}
            player.pause("paused by request")
            return _reply(player)
        if cmd == "stop":
            player.stop()
            return _reply(player)
        if cmd == "seek":
            if not player.loaded():
                return {"ok": False, "error": "no recording loaded"}
            if req.get("t") is None:
                return {"ok": False, "error": "seek wants a time or a chapter id"}
            player.seek(resolve_time(player, req["t"]))
            return _reply(player)
        # play
        want = req.get("id") or ""
        fresh = None
        if want and want != player.id or not player.loaded():
            page_id = want or (on_screen() if on_screen else "")
            if not page_id:
                return {"ok": False, "error": "no recording on screen — name a page id"}
            if load is None:
                return {"ok": False, "error": "recordings are not available here"}
            fresh = (page_id,) + tuple(load(page_id))
        # Every way in is checked before anything playing is touched.
        why = (gate or player._gate)()
        if why:
            return {"ok": False, "error": why}
        if cut is not None:
            cut()
        if fresh is not None:
            page_id, pcm, timeline, title, version, *more = fresh
            player.load(pcm, timeline, id=page_id, version=version, title=title)
            if more and more[0]:
                player.t = player._clamp(more[0])    # where the user left it
        from_t = None if req.get("t") is None else resolve_time(player, req["t"])
        if defer:
            ok, why = player.defer(from_t)
            return _reply(player) if ok else {"ok": False, "error": why}
        ok, why = player.play(from_t, gate=lambda: "")
        if not ok:
            return {"ok": False, "error": why}
        return _reply(player)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:      # noqa: BLE001 — a verb answers, never raises
        return {"ok": False, "error": f"player {cmd}: {type(e).__name__}: {e}"}


def watch(player, req, *, remember=None, touch=None) -> dict:
    """The browser is playing a recording itself (the scene-cut video
    player, vori-web/src/pages/video), and says so: ``playing`` true or
    false, and ``say``, the sentence it is voicing now.
    Two things follow, so the Mac and the browser never talk at once and
    the Mac never takes the recording's voice for the user's:

    - while the browser plays, a recording the Mac holds that is playing,
      or waiting to carry on after a reply, is paused (one sound at a time);
    - each sentence the browser voices is filed with the session's echo
      reference (``remember``) and stamps the last-audio clock (``touch``),
      exactly as a sentence the mouth speaks is.

    Never starts anything. ``{"ok": True, "paused": bool}``."""
    playing = bool(req.get("playing"))
    paused = False
    if playing and player.state in (PLAYING, INTERRUPTED):
        if player.state == INTERRUPTED:
            paused = player.hold("playing in the browser")
        else:
            player.pause("playing in the browser")
            paused = True
    say = req.get("say")
    if playing and isinstance(say, str) and say.strip():
        if remember is not None:
            remember(say.strip()[:600])
        if touch is not None:
            touch()
    return {"ok": True, "paused": paused}


def _reply(player) -> dict:
    snap = player.snapshot()
    snap["ok"] = True
    snap["title"] = getattr(player, "title", "")
    return snap


# ---- the turn marker's page: field (14.6, 3D.4) ---------------------------

def _clock(t) -> str:
    t = max(int(t), 0)
    return f"{t // 60}:{t % 60:02d}"


def _was_saying(sent, into) -> str:
    """The sentence with » before the word being spoken ``into`` seconds in,
    read off its own (seconds, chars said by then) cues: the last cue
    reached lights a word, and » goes in front of it."""
    text = str(sent.get("text") or "")
    upto = 0
    for start, chars in sent.get("cues") or []:
        if start > into:
            break
        upto = int(chars)
    upto = min(max(upto, 0), len(text))
    k = upto
    while k > 0 and text[k - 1].isspace():     # the word, not the gap after it
        k -= 1
    while k > 0 and not text[k - 1].isspace():
        k -= 1
    return f"{text[:k]}» {text[k:]}"


def describe(player) -> str:
    """The recorded form of the turn marker's ``page:`` field, from the
    player's own state and timeline:

      "Title" · recording, paused at 1:42 of 6:10 · chapter 3 of 6 (risks)
        · scene risk-retry · was saying: "The retry loop » never backs off."
        · carries on by itself after the answer

    and the shorter ``not started``, ``playing at …``, ``stopped at …`` and
    ``finished`` forms. "" when nothing is loaded."""
    with player._lock:
        tl = player._tl
        if tl is None:
            return ""
        snap = player.snapshot()
        state, t = snap["state"], float(snap["t"])
        dur = float(tl.get("duration") or 0.0)
        head = f'"{player.title}" · ' if player.title else ""
        if state == ENDED:
            return f"{head}recording, finished · {_clock(dur)} long"
        if state == IDLE and t <= 0.0:
            return f"{head}recording, not started · {_clock(dur)} long"
        verb = {PLAYING: "playing at", IDLE: "stopped at"}.get(state, "paused at")
        parts = [f"{head}recording, {verb} {_clock(t)} of {_clock(dur)}"]
        chapters = list(tl.get("chapters") or [])
        here = [k for k, c in enumerate(chapters) if float(c.get("start", 0.0)) <= t]
        cid = ""
        if here:
            cid = str(chapters[here[-1]].get("id") or "")
            parts.append(f"chapter {here[-1] + 1} of {len(chapters)} ({cid})")
        scene = ""
        for c in tl.get("cues") or []:
            if float(c.get("t", 0.0)) <= t:
                scene = str(c.get("id") or "")
        if scene and scene != cid:
            parts.append(f"scene {scene}")
        if state in (PAUSED, INTERRUPTED):
            k = player._sentence_at(t)
            if k is not None:
                sent = tl["sentences"][k]
                into = t - sent["s0"] / tl["rate"]
                parts.append(f'was saying: "{_was_saying(sent, into)}"')
            parts.append("carries on by itself after the answer"
                         if state == INTERRUPTED else "stays paused until asked")
        return " · ".join(parts)
