#!/usr/bin/env python3
"""The wall's absolute term adapts — and its relative term never will.

`ears.py`'s prosody gate ends a turn on continuous silence at
`max(absolute, floor × SMART_TURN_WALL_FLOORS)`. T2b.3 (design §2.12.5) made
the absolute half measured, over [1500, 4000], on the mechanism in
`vori/adaptive.py`. The relative half stays a fixed 2.0 and this file is
mostly about that second sentence.

The reason it needs a test rather than a comment: two adaptive terms inside
one `max()` make the wall unattributable. Today a `wall` row can say which
half fired and therefore which number to argue with. The moment somebody
wires `SMART_TURN_WALL_FLOORS` to anything that moves — a slider, a learned
multiplier, the wall's own `Adaptive` — that stops being true, quietly, and
no test that checks behaviour would notice, because the behaviour would look
fine. So §2 below reads the source and asserts the SHAPE, and §3 proves the
reader can go red by feeding it six mutations that a future well-meaning
change would look exactly like.

    python scripts/test_wall.py

The recorded-turn-log half of the done-condition — "a replay of the recorded
firings moves it downward" — is `scripts/test_wall_replay.py`.
"""
from __future__ import annotations

import ast
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np                                    # noqa: E402

from vori import ui                                   # noqa: E402
from vori.config import CFG                           # noqa: E402
from vori.ears import Ears                            # noqa: E402
from vori.wall import Wall                            # noqa: E402

BOLD, RED, GREEN, DIM = "\033[1m", "\033[31m", "\033[32m", "\033[2m"
OFF = "\033[0m"
ROOT = Path(__file__).resolve().parent.parent
FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    print(f"  {GREEN}✓{OFF} {what}" if ok else f"  {RED}✗{OFF} {what}")
    if not ok:
        FAILS.append(what)


# =========================================================================
#  the reader
# =========================================================================

#: Every module the audit walks. config.py is where the constant is DEFINED,
#: so it is read separately and held to a different rule.
CODE = ROOT / "vori"
CONFIG = "vori/config.py"
NAME = "SMART_TURN_WALL_FLOORS"


def sources() -> dict[str, str]:
    """Every `vori/**.py` as text, keyed by repo-relative path."""
    return {str(p.relative_to(ROOT)): p.read_text()
            for p in sorted(CODE.rglob("*.py"))}


def _assignments(fn: ast.AST, src: str) -> dict[str, str]:
    """`name -> source of the last thing assigned to it`, within one function.

    Plain-Name targets only. Enough to follow `wall_rel = int(...)` into the
    `max()` two lines below it, which is the only indirection the real site
    has and the only one worth teaching a reader about.
    """
    out: dict[str, str] = {}
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name):
                out[target.id] = ast.get_source_segment(src, node.value) or ""
    return out


def _executable_mentions(tree: ast.Module) -> list[int]:
    """Lines where `SMART_TURN_WALL_FLOORS` is REACHED rather than discussed.

    Docstrings are exempt: `wall.py` spends a paragraph explaining why it
    does not touch this constant, and a check that forbade saying so would
    make the code less clear in the name of keeping it correct. Every other
    string is in scope, so `getattr(CFG, "SMART_TURN_WALL_FLOORS")` is still
    a finding.
    """
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)):
            body = getattr(node, "body", None)
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                docstrings.add(id(body[0].value))
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == NAME:
            hits.append(node.lineno)
        elif isinstance(node, ast.Name) and node.id == NAME:
            hits.append(node.lineno)
        elif (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and NAME in node.value and id(node) not in docstrings):
            hits.append(node.lineno)
    return sorted(set(hits))


def audit(srcs: dict[str, str]) -> list[str]:
    """Everything that must be true of `SMART_TURN_WALL_FLOORS`. Problems out.

    Returns a list rather than raising so the red-proof below can feed it
    deliberately broken sources and read what it noticed.
    """
    bad: list[str] = []
    reads: list[tuple[str, ast.Attribute]] = []
    trees: dict[str, ast.Module] = {}

    for path, src in srcs.items():
        try:
            tree = ast.parse(src)
        except SyntaxError as e:                    # pragma: no cover
            bad.append(f"{path} does not parse: {e}")
            continue
        trees[path] = tree
        for node in ast.walk(tree):
            # (A) the name is only ever READ, and only ever off CFG.
            if isinstance(node, ast.Attribute) and node.attr == NAME:
                if not (isinstance(node.value, ast.Name)
                        and node.value.id == "CFG"):
                    bad.append(f"{path}: {NAME} read off "
                               f"{ast.dump(node.value)[:40]}, not CFG — the "
                               f"fixed multiplier now has a second source")
                if not isinstance(node.ctx, ast.Load):
                    bad.append(f"{path}: {NAME} is being WRITTEN. It is fixed; "
                               f"the only legitimate write is the _env default "
                               f"in config.py")
                if path != CONFIG:
                    reads.append((path, node))
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "setattr"
                    and len(node.args) >= 2
                    and isinstance(node.args[1], ast.Constant)
                    and node.args[1].value == NAME):
                bad.append(f"{path}: {NAME} set by setattr — fixed means fixed")

    # (F) the two modules that must never REACH it. Prose about it is fine
    # and in fact wanted — wall.py explains at length why it does not touch
    # this constant — so docstrings are exempt and everything else is not,
    # including a string handed to getattr.
    for path in ("vori/wall.py", "vori/adaptive.py"):
        if path not in trees:
            continue
        for node in _executable_mentions(trees[path]):
            bad.append(f"{path} line {node} reaches {NAME} in code. The "
                       f"adaptive side must not be able to see the fixed "
                       f"side at all — that is what keeps the two halves of "
                       f"the max() attributable")

    # (B) exactly one site, outside config.py.
    if len(reads) != 1:
        bad.append(f"{NAME} is read at {len(reads)} sites outside "
                   f"{CONFIG} ({sorted({p for p, _ in reads})}); the wall is "
                   f"computed in exactly one place and must stay that way")
        return bad
    path, read = reads[0]
    if path != "vori/ears.py":
        bad.append(f"the wall moved out of vori/ears.py to {path} — the "
                   f"checks below are pinned to the file that owns it")
        return bad

    # The enclosing function, and the `max()` inside it that IS the wall.
    src = srcs[path]
    owner = None
    for node in ast.walk(trees[path]):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if any(n is read for n in ast.walk(node)):
                owner = node
    if owner is None:                               # pragma: no cover
        bad.append(f"the {NAME} read is not inside a function")
        return bad
    names = _assignments(owner, src)

    def resolve(node: ast.expr) -> str:
        """An argument's source, following one hop through a local name."""
        seg = ast.get_source_segment(src, node) or ""
        if isinstance(node, ast.Name) and node.id in names:
            return names[node.id]
        return seg

    walls = []
    for node in ast.walk(owner):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "max" and len(node.args) == 2):
            parts = [resolve(a) for a in node.args]
            if any(NAME in p for p in parts):
                walls.append(parts)
    if len(walls) != 1:
        bad.append(f"expected exactly one max() built from {NAME} in "
                   f"{path}:{owner.name}, found {len(walls)}")
        return bad
    floors_term = next(p for p in walls[0] if NAME in p)
    other_term = next(p for p in walls[0] if NAME not in p)

    # (D) the fixed half reaches nothing that moves.
    for forbidden in ("self.wall", "Adaptive", "adaptive", ".value", ".toward",
                      ".penalise"):
        if forbidden in floors_term:
            bad.append(f"the floors term is `{floors_term}` — it reaches "
                       f"`{forbidden}`. {NAME} must be a constant times the "
                       f"floor and nothing else, or no log row can ever say "
                       f"which half of the max() moved the wall")
    if floors_term.count("CFG.") != 1:
        bad.append(f"the floors term `{floors_term}` reads more than one CFG "
                   f"value; it is floor × one fixed constant")

    # (E) ...and the OTHER half does. This is the done-condition that the
    # max() takes the adaptive absolute term, asserted where it is written.
    if "self.wall" not in other_term:
        bad.append(f"the absolute term is `{other_term}` — it does not come "
                   f"from the adaptive wall. T2b.3's whole point is that this "
                   f"half is measured")

    # (G) and the value itself, read out of config.py's source so a
    # VORI_ env var in the runner's shell cannot make this pass.
    default = None
    for node in ast.walk(trees[CONFIG]):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "_env" and len(node.args) == 2
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value == NAME
                and isinstance(node.args[1], ast.Constant)):
            default = node.args[1].value
    if default != 2.0:
        bad.append(f"{CONFIG} declares {NAME} = {default!r}, not 2.0. That "
                   f"value is the measured "
                   f"finding, not a preference; moving it is a design "
                   f"decision and this line is where it gets made on purpose")
    return bad


# =========================================================================
#  a gate to drive
# =========================================================================

class FakeTurnModel:
    def __init__(self, prob: float) -> None:
        self.prob, self.asks, self.available = prob, 0, True
        self.rows: list[tuple] = []

    def predict(self, audio):
        self.asks += 1
        return self.prob, 0.001

    def log(self, outcome, **fields):
        self.rows.append((outcome, fields))


def fresh_ears(prob: float) -> tuple[Ears, FakeTurnModel]:
    e = Ears(on_utterance=lambda *a, **k: None)
    # No prior file: a wall read off ~/.vori/wall.json would make these
    # assertions depend on how the user happened to be talking lately.
    e.wall = Wall(prior_path="")
    fake = FakeTurnModel(prob)
    e.turn_model = fake
    rng = np.random.default_rng(7)
    for _ in range(60):
        e._turn_tail.append(
            (rng.standard_normal(CFG.VAD_FRAME) * 0.1).astype(np.float32))
    return e, fake


def ms(frames: float) -> float:
    return frames * CFG.VAD_FRAME * 1000 / CFG.SAMPLE_RATE


def main() -> int:
    CFG.SMART_TURN = True
    CFG.SMART_TURN_WALL_ADAPTIVE = True
    CFG.INCOGNITO = True
    # A pinned floor: the gate asks two different questions depending on it,
    # and a floor read out of ~/.vori/rhythm.json would move every number
    # below with it.
    CFG.RHYTHM = False
    CFG.END_OF_TURN_SILENCE_MS = 500
    mv = CFG.frames_for_ms(CFG.MIN_UTTERANCE_MS)
    pause = CFG.frames_for_ms(600)
    floor_frames = CFG.frames_for_ms(CFG.END_OF_TURN_SILENCE_MS)
    rel = int(floor_frames * CFG.SMART_TURN_WALL_FLOORS)

    # -- 1. the max() takes the adaptive absolute term ------------------------
    print(f"\n{BOLD}1. the wall's absolute half is the measured one{OFF}\n")
    e, fake = fresh_ears(0.0)
    check(e.wall.ms == float(CFG.SMART_TURN_WALL_MS),
          f"a cold session starts at SMART_TURN_WALL_MS "
          f"({CFG.SMART_TURN_WALL_MS}ms) — the constant is now the centre of "
          f"a range, not the gate's answer")
    check(e.wall.frames > rel,
          f"with the floor pinned at {CFG.END_OF_TURN_SILENCE_MS}ms the "
          f"absolute half ({e.wall.frames}f) is the binding one ({rel}f "
          f"relative) — so the checks below are about IT")
    e._prosody_gate(pause, mv + 1, mv)                      # a veto to sit on
    check(not e._prosody_gate(e.wall.frames - 1, mv + 1, mv),
          "one frame short of the measured wall — still held")
    check(e._prosody_gate(e.wall.frames, mv + 1, mv) is True,
          f"the measured wall ({ms(e.wall.frames):.0f}ms) commits over a "
          f"standing veto")

    # ...and it moves the firing point with it.
    e, fake = fresh_ears(0.0)
    e.wall._adaptive.set(1600)
    moved = e.wall.frames
    e._prosody_gate(pause, mv + 1, mv)
    check(moved < CFG.frames_for_ms(CFG.SMART_TURN_WALL_MS)
          and e._prosody_gate(moved, mv + 1, mv) is True,
          f"drop the measured term to 1600ms and the turn ends at "
          f"{ms(moved):.0f}ms instead of {CFG.SMART_TURN_WALL_MS}ms — the "
          f"gate reads the estimate, not the constant")

    e, fake = fresh_ears(0.0)
    CFG.SMART_TURN_WALL_ADAPTIVE = False
    e.wall._adaptive.set(1600)
    off = e.wall.frames
    CFG.SMART_TURN_WALL_ADAPTIVE = True
    check(off == CFG.frames_for_ms(CFG.SMART_TURN_WALL_MS),
          "with SMART_TURN_WALL_ADAPTIVE off the estimate is ignored entirely "
          "and the wall is the pre-T2b.3 constant — the switch is real")

    # -- 2. the relative half is fixed, structurally --------------------------
    print(f"\n{BOLD}2. SMART_TURN_WALL_FLOORS is not read from anything "
          f"adaptive{OFF}\n")
    problems = audit(sources())
    for p in problems:
        print(f"  {RED}✗{OFF} {p}")
    FAILS.extend(problems)
    if not problems:
        print(f"  {GREEN}✓{OFF} one read, in vori/ears.py, straight off CFG, "
              f"multiplied by the floor and nothing else")
        print(f"  {GREEN}✓{OFF} the other half of the same max() is the "
              f"adaptive wall")
        print(f"  {GREEN}✓{OFF} vori/wall.py and vori/adaptive.py have never "
              f"heard of it")
        print(f"  {GREEN}✓{OFF} config.py still declares it 2.0, read from the "
              f"source so VORI_SMART_TURN_WALL_FLOORS cannot fake this")

    # ...and behaviourally, in both directions.
    e, _ = fresh_ears(0.0)
    rels = []
    for value in (CFG.SMART_TURN_WALL_MIN_MS, 2500, CFG.SMART_TURN_WALL_MAX_MS):
        e.wall._adaptive.set(value)
        rels.append(int(e.floor_frames() * CFG.SMART_TURN_WALL_FLOORS))
    e.wall.confirm_resumption(e.wall._adaptive.offer(10.0))
    rels.append(int(e.floor_frames() * CFG.SMART_TURN_WALL_FLOORS))
    check(len(set(rels)) == 1 and rels[0] == rel,
          f"the wall estimate walked its whole range and took a penalty; the "
          f"floors term never moved off {rel} frames")

    before = e.wall.ms
    CFG.END_OF_TURN_SILENCE_MS = 900
    after = e.wall.ms
    CFG.END_OF_TURN_SILENCE_MS = 500
    check(before == after,
          "and the coupling is absent in the other direction too — moving the "
          "floor does not move the measured absolute term")

    # -- 3. ...and the reader can see it break --------------------------------
    print(f"\n{BOLD}3. and that reader is not a green light wired to "
          f"nothing{OFF}\n")
    real = sources()
    ears, wallsrc, conf = real["vori/ears.py"], real["vori/wall.py"], real[CONFIG]
    mutations = (
        ("the floors term reads a learned multiplier instead of CFG",
         "vori/ears.py",
         ears.replace("CFG.SMART_TURN_WALL_FLOORS",
                      "self.wall.floors", 1)),
        ("a second adaptive factor is folded into the floors term",
         "vori/ears.py",
         ears.replace("int(frames_floor * CFG.SMART_TURN_WALL_FLOORS)",
                      "int(frames_floor * CFG.SMART_TURN_WALL_FLOORS"
                      " * self.wall.scale)", 1)),
        ("wall.py starts reading the fixed multiplier for itself",
         "vori/wall.py",
         wallsrc.replace("class Wall:",
                         "_F = CFG.SMART_TURN_WALL_FLOORS\n\n\nclass Wall:", 1)),
        ("...or reaches it by name, which is the same thing in a costume",
         "vori/wall.py",
         wallsrc.replace("class Wall:",
                         '_F = getattr(CFG, "SMART_TURN_WALL_FLOORS")'
                         "\n\n\nclass Wall:", 1)),
        ("something assigns to it at runtime",
         "vori/ears.py",
         ears.replace("        wall_abs = self.wall.frames",
                      "        CFG.SMART_TURN_WALL_FLOORS = 3.0\n"
                      "        wall_abs = self.wall.frames", 1)),
        ("the absolute half goes back to being the flat constant",
         "vori/ears.py",
         ears.replace("wall_abs = self.wall.frames",
                      "wall_abs = CFG.frames_for_ms(CFG.SMART_TURN_WALL_MS)",
                      1)),
        ("the 3.0 → 2.0 finding is quietly reverted",
         CONFIG,
         conf.replace('_env("SMART_TURN_WALL_FLOORS", 2.0)',
                      '_env("SMART_TURN_WALL_FLOORS", 3.0)', 1)),
    )
    for why, path, mutated in mutations:
        if mutated == real[path]:                   # pragma: no cover
            check(False, f"the mutation for {why!r} did not apply — this "
                         f"file has drifted and the red-proof is not running")
            continue
        broken = dict(real)
        broken[path] = mutated
        caught = audit(broken)
        check(bool(caught), f"{why}: caught")
        if caught:
            print(f"      {DIM}{caught[0][:96]}{OFF}")

    # -- 4. the two signals ---------------------------------------------------
    print(f"\n{BOLD}4. what moves it, and what it refuses to learn from{OFF}\n")
    lines: list[tuple] = []
    real_event, ui.event = ui.event, lambda *a: lines.append(a)
    try:
        # The lower signal: dead air, from firings the absolute half caused.
        w = Wall(prior_path="")
        start = w.ms
        for _ in range(CFG.SMART_TURN_WALL_MIN_FIRINGS * 3):
            w.observe_firing(silence_ms=2500, veto_silence_ms=1200,
                             absolute_bound=True)
        check(w.ms < start,
              f"{CFG.SMART_TURN_WALL_MIN_FIRINGS * 3} firings costing 1300ms "
              f"of dead air each walked it {start:.0f} → {w.ms:.0f}ms")

        # The attributability property, as behaviour this time: a firing the
        # FLOOR caused teaches the absolute term nothing.
        w = Wall(prior_path="")
        for _ in range(60):
            w.observe_firing(silence_ms=4000, veto_silence_ms=1200,
                             absolute_bound=False)
        check(w.ms == start and not w._window,
              "60 firings the relative half caused moved it 0ms and entered "
              "the window 0 times — a wall set by the floor measures the "
              "FLOOR's generosity")

        # No veto behind the pause: nothing to measure the dead air from.
        w = Wall(prior_path="")
        for _ in range(60):
            w.observe_firing(silence_ms=2500, veto_silence_ms=0,
                             absolute_bound=True)
        check(w.ms == start and not w._window,
              "a firing with no veto behind it is not a measurement — with "
              "nothing to measure from, 'dead air' would just be the wall")

        # The stuck stream the note names by number.
        w = Wall(prior_path="")
        for _ in range(60):
            w.observe_firing(silence_ms=99968, veto_silence_ms=1200,
                             absolute_bound=True)
        check(w.ms == start and not w._window,
              "the 99968ms rows are stuck streams, not turns, and never reach "
              "the estimate")

        # Neither direction of the drift may bolt.
        w = Wall(prior_path="")
        seen = [w.ms]
        for _ in range(40):
            w.observe_firing(silence_ms=2500, veto_silence_ms=2400,
                             absolute_bound=True)
            seen.append(w.ms)
        steps = [abs(b - a) for a, b in zip(seen, seen[1:])]
        check(max(steps) <= CFG.SMART_TURN_WALL_MAX_DRIFT_MS + 1e-9,
              f"the steepest single step of a 40-firing collapse was "
              f"{max(steps):.1f}ms, inside the {CFG.SMART_TURN_WALL_MAX_DRIFT_MS}"
              f"ms drift cap")
        check(seen[-1] >= CFG.SMART_TURN_WALL_MIN_MS,
              f"...and it stopped at the bottom of the range "
              f"({seen[-1]:.0f}ms ≥ {CFG.SMART_TURN_WALL_MIN_MS}ms) rather "
              f"than through it")

        # The raise signal: rare, and when it fires it does not queue.
        w = Wall(prior_path="")
        check(w.offer_resumption(1000.0) == 0,
              "no wall-terminated turn behind it — speech starting is not "
              "evidence about a wall that never fired")
        w.note_wall_fired(1000.0)
        late = (CFG.SMART_TURN_WALL_RESUME_MS / 1000) + 0.5
        check(w.offer_resumption(1000.0 + late) == 0,
              f"and neither is speech {late:.1f}s later — the raise signal is "
              f"'the user carried on', not 'they spoke again eventually'")
        w.note_wall_fired(1000.0)
        tok = w.offer_resumption(1000.4)
        check(tok != 0 and w.offer_resumption(1000.5) == 0,
              "the user carried on 400ms later: one token, and the firing is spent "
              "— one mistake is one piece of evidence")
        low = w.ms
        w.drop_resumption(tok)
        check(w.ms == low,
              "dropped at the door (our echo, a stranger): no evidence either "
              "way, and the wall does not move")
        w.note_wall_fired(2000.0)
        tok = w.offer_resumption(2000.4)
        w.confirm_resumption(tok)
        rose = w.ms - low
        check(rose > CFG.SMART_TURN_WALL_MAX_DRIFT_MS,
              f"confirmed, it stretched {rose:.0f}ms in one event — past the "
              f"{CFG.SMART_TURN_WALL_MAX_DRIFT_MS}ms drift cap, because a "
              f"cut-off is evidence and not drift (adaptive.py property 4)")
        w.note_wall_fired(3000.0)
        w.confirm_resumption(w.offer_resumption(3000.4))
        check(w.ms - low > rose,
              "twice in a row compounds — being told the same thing again is "
              "much stronger evidence than being told it once")
    finally:
        ui.event = real_event
    check(any("[wall]" in a[1] for a in lines if len(a) > 1),
          f"and all of it said so on screen ({len(lines)} [wall] debug lines) "
          f"— this number has no settings surface yet, so the log is the only "
          f"place a bad session shows up")

    # -- 5. the cold start ----------------------------------------------------
    print(f"\n{BOLD}5. the cross-session prior, clamped where it can hurt{OFF}\n")
    with tempfile.TemporaryDirectory(prefix="wall-prior-") as tmp:
        path = Path(tmp) / "wall.json"
        check(Wall(prior_path=str(path)).ms == float(CFG.SMART_TURN_WALL_MS),
              "no file yet — the first session opens at SMART_TURN_WALL_MS")
        path.write_text('{"wall_ms": 2800.0}')
        check(Wall(prior_path=str(path)).ms == 2800.0,
              "a stored wall above the start floor is honoured")
        path.write_text('{"wall_ms": 1550.0}')
        check(Wall(prior_path=str(path)).ms
              == float(CFG.SMART_TURN_WALL_MIN_START_MS),
              f"a stored wall of 1550ms opens at "
              f"{CFG.SMART_TURN_WALL_MIN_START_MS}ms instead — yesterday's "
              f"descent has no evidence behind it this morning, and for THIS "
              f"constant the un-evidenced risk is being too eager")
        path.write_text('{"wall_ms": 99999.0}')
        check(Wall(prior_path=str(path)).ms == float(CFG.SMART_TURN_WALL_MAX_MS),
              "an impossible prior lands on the ceiling, not in the session")
        path.write_text("not json at all")
        check(Wall(prior_path=str(path)).ms == float(CFG.SMART_TURN_WALL_MS),
              "a corrupt file is a first session, not a fault")

    print()
    if FAILS:
        print(f"  {BOLD}{len(FAILS)} failed{OFF}")
        return 1
    print(f"  {BOLD}the absolute half of the wall is measured, and the "
          f"relative half cannot become so without this file going red{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
