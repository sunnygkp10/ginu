#!/usr/bin/env python3
"""Per-conversation de-duplication of the per-turn memory blocks.

The waste: `_turn_context` retrieved its top N every turn and nothing
remembered what earlier turns had already sent, so a note that kept
matching arrived with its full body turn after turn. The session now keeps
a map of the notes this conversation already carries, keyed by path and
content hash.

Guards, each against the real `VoiceSession._send_turn` over a real vault:
  - a note sent whole is left out of later turns, and the top N is NOT
    backfilled from below the cut
  - every hit already sent → no learned block at all
  - an edited note is a new key and is sent again
  - marked only once `bridge.send` has written the turn: a send that raises
    marks nothing, an interruption after delivery unmarks nothing
  - a context swap / start-fresh empties the map; so does a compaction the
    CLI reports (its own auto-compact included) and a restart with no
    session to resume
  - a model change (`_apply_restart`, `_apply_conversation_model`) keeps it
  - the credit tag is decided on the filtered list, and nobody is credited
    when the note that would have been was filtered out
  - the retrieval log counts only what reached the prompt
  - the personal catch-up obeys the same map
  - an IDE tab (no map) still gets every note, every turn
  - a settings change a `/model` choice outranks comes back with a notice

Run:  python scripts/test_memory_dedup.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import zlib
from types import SimpleNamespace

# The worktree's own vori, not whatever the shared venv imports.
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_tmp = tempfile.mkdtemp(prefix="vori-memdedup-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")
os.environ.pop("VORI_MODEL", None)

import numpy as np                                                  # noqa: E402

from vori import cli_bridge, pause, ui                              # noqa: E402
from vori.config import CFG                                         # noqa: E402
from vori.memory import notes, retrieval_log, retrieve              # noqa: E402
from vori.memory.embeddings import EmbeddingStore                   # noqa: E402
from vori.session import VoiceSession                               # noqa: E402
from vori.storage import bootstrap                                  # noqa: E402
from vori.storage.index import Index                                # noqa: E402
from vori.storage.writer import VaultWriter                         # noqa: E402

assert VoiceSession.__module__ and os.path.abspath(
    sys.modules["vori.session"].__file__).startswith(ROOT), \
    "imported someone else's vori"

CFG.INCOGNITO = True
CFG.UI_COMPONENTS = False
CFG.OUTBOUND = True
CFG.SILENCE_NUDGE = False
CFG.ABSENCE = False
CFG.ACK_TONE = False
CFG.SAVE_AUDIO = False
CFG.TURN_DEBOUNCE_MS = 0
CFG.DIAGNOSTICS = False
CFG.SHOW_TIMING = False
CFG.SHOW_COST = False
CFG.SPOKEN_ACKS = False
CFG.MODEL = ""

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


class BagOfWords:
    def encode(self, texts):
        out = np.zeros((len(texts), 256))
        for i, t in enumerate(texts):
            for tok in t.lower().split():
                out[i, zlib.crc32(tok.encode()) % 256] += 1.0
        return out / (np.linalg.norm(out, axis=1, keepdims=True) + 1e-12)


class FakeMemory:
    def __init__(self, vault, index, store, k):
        self.vault, self.index, self.store = vault, index, store
        self.cfg = retrieve.RetrievalConfig(k=k)


class Mouth(SimpleNamespace):
    def __init__(self) -> None:
        super().__init__(
            is_speaking=False, muted=False, first_audio_at=None,
            delivery_fault=lambda: "",
            silent_for=float("inf"), has_salvage=False, cut_remaining=None,
            output_level=0.0, playback_position=None, said=[], stops=[], ducks=[])
        self.say = lambda text: self.said.append(text)
        self.stop = lambda salvage=False: self.stops.append(salvage)
        self.duck = lambda: None
        self.unduck = lambda: None
        self.stop_bed = lambda: None
        self.play_audio = lambda a: None
        self.resume = lambda: None
        self.drop_salvage = lambda: None
        self.mark_turn_start = lambda: None


class Bridge:
    """Records what it was sent; `fail` makes the write itself raise,
    `interrupted` makes the delivered turn come back cut short."""
    alive = True

    def __init__(self, session_id: str | None = "cli-1") -> None:
        self.payloads: list[str] = []
        self.fail = False
        self.interrupted = False
        self.session_id = session_id
        self.workdir = _tmp
        self.model = "opus"
        self.platform = "claude"
        self.restarts: list[bool] = []

    def send(self, payload: str):
        if self.fail:
            raise BrokenPipeError("the CLI went away mid-write")
        self.payloads.append(payload)
        return None

    def wait_for_turn(self, timeout=600.0, turn=None):
        t = cli_bridge.Turn(text_blocks=["ok"], tool_calls=[])
        t.was_interrupted = self.interrupted
        return t

    def restart(self, resume: bool = True) -> None:
        self.restarts.append(resume)

    def start(self) -> None:
        pass

    def stop(self, grace: float = 5.0) -> None:
        pass


def put(w, title, body, scope="conventions", kind="convention"):
    n = notes.new_note(scope=scope, kind=kind, title=title, body=body,
                       actor="user", ref="s1")
    asyncio.run(w.write([(n.path, n.render())], actor="user",
                        reason="memory-new"))
    return n


def learned(payload: str) -> str:
    """The learned block of one payload, or ""."""
    head = "[memory — learned"
    if head not in payload:
        return ""
    return payload[payload.index(head):].split("\n\n", 1)[0]


def main() -> int:
    v = bootstrap.start(skip_lock=True).vault
    idx = Index.load_or_rebuild(v)
    w = VaultWriter(v, index=idx)
    # Five conventions that all match "deploy staging"; k=3 cuts two off.
    made = [put(w, f"deploy staging rule {i}", f"Body {i}: deploy staging carefully.")
            for i in range(5)]
    mine = put(w, "Marlow is planting tulips in november",
               "Packing starts the first week.", scope=notes.PERSONAL_SCOPE,
               kind="fact")
    store = EmbeddingStore(v, idx, model_name="fake", encoder=BagOfWords())
    store.ensure_current()
    mem = FakeMemory(v, idx, store, k=3)
    retrieval_log.reset_cache()

    def session(bridge=None) -> VoiceSession:
        pause.clear()
        s = VoiceSession(no_ears=True)
        s.mouth = Mouth()
        s.mouth.muted = False
        s._work = None
        s._memory = mem
        s._personal_offered = True      # the catch-up has its own section
        s.bridge = bridge or Bridge()
        return s

    # ------------------------------------------------------------------
    print("\n\033[1m1. a note sent whole is not sent again, and nothing "
          "backfills\033[0m")
    s = session()
    s._send_turn("deploy staging", from_user=True)
    first = learned(s.bridge.payloads[-1])
    top = [n for n in made if n.meta.title in first]
    check("the first turn carries the top three", len(top), 3)
    check("…and they are marked sent", len(s._memory_sent_map()), 3)
    s._send_turn("deploy staging", from_user=True)
    check("every hit already sent → no learned block at all",
          learned(s.bridge.payloads[-1]), "")
    rest = [n for n in made if n not in top]
    check("…and the two below the cut were NOT pulled up to fill it",
          any(n.meta.title in s.bridge.payloads[-1] for n in rest), False)
    # One of the three forgotten: the next turn has exactly that one.
    s._memory_sent_map().pop(next(iter(s._memory_sent_map())))
    s._send_turn("deploy staging", from_user=True)
    block = learned(s.bridge.payloads[-1])
    check("a partly-sent top three sends only what is new, no backfill",
          sum(n.meta.title in block for n in made), 1)

    # ------------------------------------------------------------------
    print("\n\033[1m2. an edited note is a new key and is sent again\033[0m")
    edited = top[0]
    text = v.read(edited.path).replace(
        "deploy staging carefully.", "deploy staging carefully, after 6pm.")
    asyncio.run(w.write([(edited.path, text)], actor="user",
                        reason="memory-edit"))
    store.ensure_current()
    # Asked by its own title, so the edit cannot simply have pushed it
    # below the cut — what is being tested is the key, not the ranking.
    s._send_turn(edited.meta.title, from_user=True)
    block = learned(s.bridge.payloads[-1])
    check("the edited note comes back", edited.meta.title in block, True)
    check("…with its new body", "after 6pm" in block, True)
    check("…and the unedited ones still do not",
          sum(n.meta.title in block for n in top[1:]), 0)

    # ------------------------------------------------------------------
    print("\n\033[1m3. marked only on delivery\033[0m")
    s = session()
    s.bridge.fail = True
    try:
        s._send_turn("deploy staging", from_user=True)
    except BaseException:       # noqa: BLE001 — the raise is the scenario
        pass
    check("a send that raised marks nothing", s._memory_sent_map(), {})
    s.bridge.fail = False
    s.bridge.interrupted = True
    s._send_turn("deploy staging", from_user=True)
    check("delivered then interrupted: still marked",
          len(s._memory_sent_map()), 3)
    s.bridge.interrupted = False
    epoch = s._memory_sent_epoch
    s._memory_sent_reset("test")
    s._memory_mark_sent([("x.md", "h")], epoch)
    check("a reset between build and delivery: the stale marks are dropped",
          s._memory_sent_map(), {})
    s._send_turn("deploy staging", from_user=False)
    check("a system turn carries no memory and marks nothing",
          s._memory_sent_map(), {})

    # ------------------------------------------------------------------
    print("\n\033[1m4. resets: swap, fresh, compaction, restart without "
          "a session\033[0m")

    def primed() -> VoiceSession:
        x = session()
        x._send_turn("deploy staging", from_user=True)
        assert len(x._memory_sent_map()) == 3
        return x

    s = primed()
    s.swap_install(Bridge("cli-2"))
    check("a context swap empties the map", s._memory_sent_map(), {})

    s = primed()
    s.swap_gap = lambda: (True, "")
    s.swap_build_bridge = lambda: Bridge("cli-3")
    s._fresh_pending, s._fresh_conv_id = "fresh", "conv-new"
    s._fresh_try_install()
    check("a fresh conversation empties the map", s._memory_sent_map(), {})
    s._send_turn("deploy staging", from_user=True)
    check("…and the notes go again on the new one",
          sum(n.meta.title in learned(s.bridge.payloads[-1]) for n in made), 3)

    s = primed()
    real = cli_bridge.ClaudeBridge(on_text=lambda t: None)
    real.on_compact = s._on_bridge_compacted
    real._handle({"type": "system", "subtype": "compact_boundary",
                  "compact_metadata": {"trigger": "auto", "pre_tokens": 1}})
    check("the CLI's own auto-compact (compact_boundary) empties the map",
          s._memory_sent_map(), {})
    s = primed()
    real.on_compact = s._on_bridge_compacted
    real._handle({"type": "system", "subtype": "status",
                  "compact_result": "failed", "compact_error": "x"})
    check("a compaction that failed leaves it alone",
          len(s._memory_sent_map()), 3)
    real._handle({"type": "system", "subtype": "status",
                  "compact_result": "success"})
    check("vori's own /compact succeeding empties it",
          s._memory_sent_map(), {})

    s = primed()
    s._continuity_resume_failed("no conversation found")
    check("a resume that failed over to fresh empties the map",
          s._memory_sent_map(), {})

    s = primed()
    s.bridge.session_id = None
    s._apply_restart("model", "sonnet")
    check("a restart with no session to resume empties the map",
          s._memory_sent_map(), {})

    class MovingBridge(Bridge):
        """A resume the CLI answered with a different session id."""
        def restart(self, resume: bool = True) -> None:
            super().restart(resume)
            self.session_id = "cli-2"

    s = primed()
    s.bridge = MovingBridge("cli-1")
    s._apply_restart("model", "sonnet")
    check("a restart that resumes onto a DIFFERENT session id empties the map",
          s._memory_sent_map(), {})

    # ------------------------------------------------------------------
    print("\n\033[1m5. a model change keeps the conversation, and the map\033[0m")
    s = primed()
    s._apply_restart("model", "sonnet")
    check("the bridge did restart, resuming", s.bridge.restarts, [True])
    check("…and the map is untouched", len(s._memory_sent_map()), 3)
    s = primed()
    s.bridge.model = "opus"
    s._apply_conversation_model("sonnet")
    check("the settings door restarts too", s.bridge.restarts, [True])
    check("…and keeps the map", len(s._memory_sent_map()), 3)
    s._send_turn("deploy staging", from_user=True)
    check("…so the next turn after it sends nothing again",
          learned(s.bridge.payloads[-1]), "")

    # ------------------------------------------------------------------
    print("\n\033[1m6. the personal catch-up obeys the same map\033[0m")
    s = session()
    s._personal_offered = False
    s._send_turn("hello there", from_user=True)
    check("the catch-up went out", "planting tulips" in s.bridge.payloads[-1])
    key = next((k for k in s._memory_sent_map() if k[0] == mine.path), None)
    check("…and its whole note is marked", key is not None, True)
    s._send_turn("marlow is planting tulips in november", from_user=True)
    check("so learned recall does not send it a second time",
          "Packing starts" in learned(s.bridge.payloads[-1]), False)
    s = session()
    s._personal_offered = False
    s._memory_sent_map()[key] = 0
    s._send_turn("hello there", from_user=True)
    check("a catch-up note already in the map is left out of the catch-up",
          "planting tulips" in s.bridge.payloads[-1], False)

    # ------------------------------------------------------------------
    print("\n\033[1m7. an IDE tab (no map) is unchanged\033[0m")
    s = session()
    a = s._turn_context("deploy staging")
    b = s._turn_context("deploy staging")
    check("the block comes every time", bool(learned(a)) and learned(a) == learned(b))
    check("…and nothing is remembered for the main conversation",
          s._memory_sent_map(), {})

    # ------------------------------------------------------------------
    print("\n\033[1m8. credit and the retrieval log on the filtered list\033[0m")
    real_recall, real_render = retrieve.recall, retrieve.render_context
    real_record = retrieval_log.record
    floor, margin = CFG.MEMORY_ATTRIBUTION_FLOOR, CFG.MEMORY_ATTRIBUTION_MARGIN
    CFG.MEMORY_ATTRIBUTION_FLOOR, CFG.MEMORY_ATTRIBUTION_MARGIN = 0.3, 0.2

    def hit(path, score):
        return retrieve.Hit(path, {"id": path, "content_hash": "h",
                                   "title": path}, score)
    # A leads B by far; B leads C by enough to be credited on its own.
    field = [hit("a.md", 0.9), hit("b.md", 0.5), hit("c.md", 0.3)]
    got: dict = {}
    retrieve.recall = lambda *a, **k: list(field)
    retrieve.render_context = lambda vault, hits, **k: (
        got.update(credit=k.get("attributed", ""),
                   shown=[h.path for h in hits]) or "x")
    retrieval_log.record = lambda hits, **k: got.update(
        counted=[h.path for h in hits]) or 0
    try:
        s = session()
        sent = {}
        s._turn_context("q", sent=sent, pending=[])
        check("nothing filtered: the top note is credited, as before",
              got["credit"], "a.md")
        sent[("c.md", "h")] = 1
        s._turn_context("q", sent=sent, pending=[])
        check("a lower note filtered: the top note is still credited",
              got["credit"], "a.md")
        sent[("a.md", "h")] = 1
        s._turn_context("q", sent=sent, pending=[])
        check("the would-be credited note filtered: nobody is credited",
              got["credit"], "")
        check("…though the survivor alone would have cleared the bar",
              retrieve.attributable([field[1]]) is not None, True)
        check("the log counts only what reached the prompt",
              got["counted"], ["b.md"])
        check("…which is what was rendered", got["shown"], ["b.md"])
    finally:
        retrieve.recall, retrieve.render_context = real_recall, real_render
        retrieval_log.record = real_record
        CFG.MEMORY_ATTRIBUTION_FLOOR, CFG.MEMORY_ATTRIBUTION_MARGIN = floor, margin

    # ------------------------------------------------------------------
    print("\n\033[1m9. a settings change a /model choice outranks says "
          "so\033[0m")
    s = session()
    s.bridge.model = "haiku"
    CFG.MODEL = "haiku"
    try:
        said = s._apply_conversation_model("sonnet")
        check("nothing restarts — the session choice still wins",
              s.bridge.restarts, [])
        check("…and the settings page is told why",
              said, "saved — applies from the next session (this session "
                    "is on haiku by request)")
        check("no notice when the row already matches what runs",
              s._apply_conversation_model("haiku"), "")
        from vori import models
        moved = []

        def outranked(model):
            moved.append(model)
            return VoiceSession._apply_conversation_model(s, model)
        stub = SimpleNamespace(_apply_conversation_model=outranked)
        ok, _msg, extra = VoiceSession._set_engine_row(
            stub, "conversation", "claude-sonnet-5-5", True, None)
        check("the row still saves", (ok, models.read_engine_settings()
                                      ["rows"]["conversation"]["pinned"]),
              (True, True))
        check("…and the act returns the notice for the page",
              "applies from the next session" in extra.get("notice", ""), True)
        models.write_engine_settings(
            rows={"conversation": {"alias": None, "pinned": False}},
            overwrite_pinned=True)
    finally:
        CFG.MODEL = ""
    check("with no /model choice there is no notice",
          VoiceSession._apply_conversation_model(session(), "opus"), "")

    passed = sum(_results)
    print(f"\n{passed}/{len(_results)} passed")
    return 0 if passed == len(_results) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        pause.clear()
        ui.event  # keep the import used
