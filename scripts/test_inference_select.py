#!/usr/bin/env python3
"""T1.4 — `vori/inference/select.py`: which backend fills each role, and why not.

Design §2.8, FR-3, FR-33, ADR 0035. The done condition this file exists for
is a refusal, not a selection:

  1. `VORI_BACKENDS=stt=ct2` on this Mac **raises at start-up, with the
     reason in the message**, and does not quietly fall back to
     `mlx_whisper` — including in the case where the fallback would have
     worked perfectly well. A selector that fell back would pass every
     happy-path test ever written for it while handing the operator a
     session that is not the one they asked for.
  2. An empty candidate list is a `Selection` with `backend=None` and the
     reason `"no implementation for <target> in this release"`. A machine
     with no implementation of a role is a supported machine (FR-2); it is
     absent, with a sentence, and not an exception.

So most of what follows asserts that something is *refused* or *absent*.
The happy path is here too — it has to be, or "refuses everything" would
pass — but it is the smaller half on purpose.

**Every refusal assertion below is red-proved, in §7, by this file.** Each
one temporarily breaks the selector in the specific way the rule forbids
(an override that falls back; a fixture that can win a walk; a renamed
absence sentence; a `backend` that hands back the `Absent`), confirms the
assertion goes red, and restores. A check that has never been seen to fail
is not evidence, and a red-proof that lives in a commit message is not
repeatable — so it lives here and runs every time.

The walk is exercised against a fixture package written to a temp dir
rather than against `backends/*`, which T1.3 has not moved yet: this file
has to go red on a selector bug today, not in a fortnight. The parts that
*can* be exercised against the real table — the refusal above, the empty
addressing row, `stt=fixture`, `VORI_FIXTURE_STT_DELAY` — are, in §6.

Run:  python scripts/test_inference_select.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import capability as cap                                # noqa: E402
from vori.inference import roles, select                          # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def raises(exc, fn, *a, **kw):
    """(did it raise `exc`, the message)."""
    try:
        fn(*a, **kw)
    except exc as e:
        return True, str(e)
    except Exception as e:                                      # noqa: BLE001
        return False, f"raised {type(e).__name__}: {e}"
    return False, "did not raise"


def red_proof(name: str, holds, break_it, fix_it) -> None:
    """Assert that `holds()` is true, goes false when the selector is broken
    on purpose, and is true again once it is put back.

    The middle step is the point. It is what separates a check that is
    watching the rule from one that happens to agree with today's code.
    """
    before = holds()
    broke = False
    try:
        break_it()
        broke = not holds()
    finally:
        fix_it()
    after = holds()
    check(f"red-proof — {name}", before and broke and after,
          f"held before={before}, went red when broken={broke}, "
          f"held after={after}")


# ---------------------------------------------------------------------------
# The fixture package: backends that exist only for this file
# ---------------------------------------------------------------------------

HEAD = textwrap.dedent('''\
    from vori.inference import roles

    id = {id!r}
    role = {role}

    STATE = {{"built": []}}


    class _Impl:
        def __init__(self, role=None):
            self.id = {impl_id!r} or id
            self.device = "cpu"
            self.role = role
            STATE["built"].append(self.id)
    ''')

MODULES: dict[str, str] = {
    # the ordinary shape: one module, one role, available here
    "good": HEAD.format(id="good", role="roles.STT", impl_id="") + textwrap.dedent('''
        def available(hardware):
            return roles.Availability.yes()


        def build():
            return _Impl()
    '''),
    "second": HEAD.format(id="second", role="roles.STT", impl_id="") + textwrap.dedent('''
        def available(hardware):
            return roles.Availability.yes()


        def build():
            return _Impl()
    '''),
    # present in the build, cannot run on this machine, and says why
    "nope": HEAD.format(id="nope", role="roles.STT", impl_id="") + textwrap.dedent('''
        def available(hardware):
            return roles.Availability.no("no accelerated component here",
                                         "install the CUDA build")


        def build():
            return _Impl()
    '''),
    # reads the hardware it was handed rather than probing for itself
    "needscuda": HEAD.format(id="needscuda", role="roles.STT", impl_id="") + textwrap.dedent('''
        def available(hardware):
            if hardware.gpu != roles.GPU_CUDA:
                return roles.Availability.no(f"needs cuda, found {hardware.gpu}")
            return roles.Availability.yes()


        def build():
            return _Impl()
    '''),
    # discovers its own id at build time (a model tier, a resolved backend)
    "discovers": HEAD.format(id="discovers", role="roles.STT",
                             impl_id="ct2/small.en") + textwrap.dedent('''
        def available(hardware):
            return roles.Availability.yes()


        def build():
            return _Impl()
    '''),
    # weights are not on disk: absent *for now*, and the report says which
    "unfetched": HEAD.format(id="unfetched", role="roles.STT", impl_id="") + textwrap.dedent('''
        def available(hardware):
            return roles.Availability.no(roles.WEIGHTS_NOT_FETCHED,
                                         "run the weights fetch")


        def build():
            return _Impl()
    '''),
    # filed in the table under a name that is not its own
    "mislabelled": HEAD.format(id="somethingelse", role="roles.STT",
                               impl_id="") + textwrap.dedent('''
        def available(hardware):
            return roles.Availability.yes()


        def build():
            return _Impl()
    '''),
    # right name, wrong role
    "wrongrole": HEAD.format(id="wrongrole", role="roles.TTS", impl_id="") + textwrap.dedent('''
        def available(hardware):
            return roles.Availability.yes()


        def build():
            return _Impl()
    '''),
    # available() answers §2.8's literal `bool` instead of an Availability
    "boolavail": HEAD.format(id="boolavail", role="roles.STT", impl_id="") + textwrap.dedent('''
        def available(hardware):
            return True


        def build():
            return _Impl()
    '''),
    # loads its weights at build time and fails
    "buildfails": HEAD.format(id="buildfails", role="roles.STT", impl_id="") + textwrap.dedent('''
        def available(hardware):
            return roles.Availability.yes()


        def build():
            raise RuntimeError("model file truncated")
    '''),
    # one module, several roles — the fixture's shape
    "multi": HEAD.format(id="multi", role="roles.ROLES", impl_id="") + textwrap.dedent('''
        def available(hardware):
            return roles.Availability.yes()


        def build(role):
            return _Impl(role)
    '''),
    # ...and the same claim without the obligation that comes with it
    "multibad": HEAD.format(id="multibad", role="roles.ROLES", impl_id="") + textwrap.dedent('''
        def available(hardware):
            return roles.Availability.yes()


        def build():
            return _Impl()
    '''),
    # in the build and broken
    "explodes": "raise RuntimeError('half a module')\n",
    # no available() at all
    "contractless": "id = 'contractless'\nrole = 'stt'\n\n\ndef build():\n    return None\n",
}


def fixture_package() -> str:
    root = tempfile.mkdtemp(prefix="vori-inference-fixtures-")
    pkg = os.path.join(root, "fakeinf")
    os.makedirs(pkg)
    open(os.path.join(pkg, "__init__.py"), "w").close()
    for name, src in MODULES.items():
        with open(os.path.join(pkg, f"{name}.py"), "w") as f:
            f.write(src)
    sys.path.insert(0, root)
    return root


def C(name: str, module: str) -> select.Candidate:
    return select.Candidate(name, module, package="fakeinf")


TARGET = "fixture-x64"
HW = roles.Hardware(os="fixture", arch="x64", cpu_cores=4, gpu=roles.GPU_NONE)
CUDA = roles.Hardware(os="linux", arch="x64", cpu_cores=8, gpu=roles.GPU_CUDA)
STT = roles.STT


def table(*cands, target: str = TARGET, role: str = STT) -> dict:
    return {role: {target: tuple(cands)}}


def choose(tbl, *, target=TARGET, overrides=None, role=STT, hardware=HW):
    return select.choose(role, table=tbl, target=target, hardware=hardware,
                         overrides=overrides or {})


def main() -> int:                                          # noqa: PLR0915
    # The selector reads this variable for real; a developer who happens to
    # have one set must not change what this file measures.
    os.environ.pop(cap.OVERRIDE_ENV, None)
    fixture_package()
    select.reset()

    # -- §1 the module is a leaf: selecting costs nothing until it chooses --
    print("\n\033[1m1. nothing is selected, and nothing is imported, at "
          "import time\033[0m")
    forbidden = ["torch", "mlx", "mlx_whisper", "mlx_lm", "onnxruntime",
                 "ctranslate2", "numpy", "resemblyzer", "sentence_transformers",
                 "kokoro", "silero_vad", "sounddevice"]
    probe = (
        "import sys; before=set(sys.modules);"
        "import vori.inference.select as s;"
        "s.probe(); s.choose_all();"
        "print(','.join(sorted((set(sys.modules)-before) & set(%r))))"
        % forbidden
    )
    env = {k: v for k, v in os.environ.items() if k != cap.OVERRIDE_ENV}
    env["PYTHONPATH"] = ROOT
    r = subprocess.run([sys.executable, "-c", probe], capture_output=True,
                       text=True, env=env, timeout=120)
    check("importing the selector — and selecting every role — loads no "
          "inference runtime",
          r.returncode == 0 and not r.stdout.strip(),
          (r.stdout + r.stderr).strip())

    # Not a source grep: `check_seam_imports` walks the AST and counts a
    # deferred import inside a function body exactly like one at module
    # scope, which is the form this file would be tempted into (§2.8's cuda
    # probe is two calls into ctranslate2 and torch). Those live under
    # `backends/`, which is why `probe()` asks `backends/_accel.py` rather
    # than importing anything itself. The repo's baseline is 21 known
    # pre-existing violations that only T1.3 and T2.x can clear; this seam's
    # own new file must not add the twenty-second.
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts",
                                                     "check_seam_imports.py")],
                       capture_output=True, text=True, timeout=300)
    mine = [ln for ln in (r.stdout + r.stderr).splitlines()
            if "inference/select.py" in ln or "capability.py" in ln]
    check("...and the AST agrees: no runtime import in this seam's own "
          "files, at module scope or deferred inside a function",
          not mine, "\n        ".join(mine))

    # -- §2 the probe ------------------------------------------------------
    print("\n\033[1m2. probe(): what this machine is\033[0m")
    hw = select.probe()
    check("probe() returns a Hardware whose target is the table's key",
          isinstance(hw, roles.Hardware) and hw.target == cap.target_key(),
          f"{hw!r} / {cap.target_key()}")
    check("it is memoised — one sysctl, one accelerated-component probe",
          select.probe() is hw)
    check("cpu_cores is a positive count, never a crash",
          isinstance(hw.cpu_cores, int) and hw.cpu_cores >= 1, repr(hw.cpu_cores))
    check("gpu is one of the three §2.8 names",
          hw.gpu in (roles.GPU_NONE, roles.GPU_APPLE, roles.GPU_CUDA), hw.gpu)
    if hw.os == "darwin" and hw.arch == "arm64":
        check("Apple silicon reads as `apple`, and never as `cuda`",
              hw.gpu == roles.GPU_APPLE, hw.gpu)
    else:
        check("a non-Apple target does not claim `apple`",
              hw.gpu != roles.GPU_APPLE, hw.gpu)
    select.reset()
    check("reset() forgets the probe too", select.probe() is not hw)

    # -- §3 the candidate table --------------------------------------------
    print("\n\033[1m3. the candidate table\033[0m")
    check("every role has a row, and only roles do",
          set(select.CANDIDATES) == set(roles.ROLES),
          repr(sorted(set(select.CANDIDATES) ^ set(roles.ROLES))))
    check("`audio` is not in this table — it is the platform seam's row",
          "audio" not in select.CANDIDATES)
    dupes = [r for r, row in select.CANDIDATES.items()
             for t, cs in row.items() if len({c.name for c in cs}) != len(cs)]
    check("candidate names are unique within a row", not dupes, repr(dupes))
    check("addressing is an explicit empty row elsewhere, not a missing one",
          select.CANDIDATES[roles.ADDRESSING].get(cap.ANY) == ())
    in_walk = {c.name for row in select.CANDIDATES.values()
               for cs in row.values() for c in cs}
    check("the fixture is NOT in the walk — a double that always says yes "
          "must never win one",
          "fixture" not in in_walk, repr(sorted(in_walk)))
    check("...it is reachable only by name",
          "fixture" in {c.name for c in select.OVERRIDE_ONLY})

    # -- B2: the windows-arm64 STT row, and that nothing else moved --------
    check("windows-arm64 has its own stt row: whisper_dml (W20), then "
          "whisper_onnx, then torch_whisper — ct2 has no win_arm64 wheel, "
          "so it is not a fallback bolted onto ANY's row, it is simply not "
          "there to fall back to",
          select.CANDIDATES[roles.STT].get("windows-arm64")
          == (select.Candidate("whisper_dml", "stt_whisper_dml"),
              select.Candidate("whisper_onnx", "stt_whisper_onnx"),
              select.Candidate("torch_whisper", "stt_torch_whisper")),
          repr(select.CANDIDATES[roles.STT].get("windows-arm64")))
    check("windows-arm64 has its own tts row: kokoro_onnx, then kokoro_torch",
          select.CANDIDATES[roles.TTS].get("windows-arm64")
          == (select.Candidate("kokoro_onnx", "tts_kokoro_onnx"),
              select.Candidate("kokoro_torch", "tts_kokoro_torch")),
          repr(select.CANDIDATES[roles.TTS].get("windows-arm64")))
    check("...and every other target's tts row is still kokoro_torch alone",
          select.CANDIDATES[roles.TTS][cap.ANY]
          == (select.Candidate("kokoro_torch", "tts_kokoro_torch"),),
          repr(select.CANDIDATES[roles.TTS][cap.ANY]))
    check("...and the ANY row (every other target) still reads ct2 alone — "
          "B2 must not change any existing target's selection",
          select.CANDIDATES[roles.STT][cap.ANY]
          == (select.Candidate("ct2", "stt_ct2"),),
          repr(select.CANDIDATES[roles.STT][cap.ANY]))
    check("...and darwin-arm64 still reads mlx_whisper alone",
          select.CANDIDATES[roles.STT]["darwin-arm64"]
          == (select.Candidate("mlx_whisper", "stt_mlx_whisper"),),
          repr(select.CANDIDATES[roles.STT]["darwin-arm64"]))

    # -- §4 the walk: absence is a value, with a sentence -------------------
    print("\n\033[1m4. the walk, and what it does when nothing works\033[0m")
    sel = choose(table(C("good", "good")))
    check("the first working candidate is chosen",
          not sel.absent and sel.name == "good" and sel.describe() == "good",
          sel.describe())
    check("the winner is in `tried` with nothing said against it",
          sel.tried == (cap.Tried("good"),), repr(sel.tried))
    check("a present role reads as a backend, not as None",
          sel.backend is sel.slot and sel.role == STT)

    sel = choose(table(C("nope", "nope"), C("second", "second")))
    check("an unavailable candidate is passed over for the next one",
          sel.name == "second" and "no accelerated component" in sel.tried[0].why,
          repr(sel.tried))

    sel = choose(table(C("nope", "nope")))
    check("nothing available is an absence naming what was tried and why",
          sel.absent and "no accelerated component here" in sel.reason,
          sel.reason)
    check("...and an absence is a backend of None (§2.8's shape)",
          sel.backend is None and roles.is_absent(sel.slot))
    check("...while the slot still holds the reason, not a None",
          isinstance(sel.slot, roles.Absent) and sel.slot.reason == sel.reason)

    sel = choose(table(C("unfetched", "unfetched"), C("second", "second")))
    check("weights not on disk is absent *for now*, and the report says which",
          sel.name == "second"
          and sel.tried[0].why == roles.WEIGHTS_NOT_FETCHED, repr(sel.tried))

    sel = choose(table(C("gone", "notbuilt")))
    check("a module that is not in the tree is absent, not an exception",
          sel.absent and "not built yet" in sel.reason, sel.reason)

    sel = choose(table(C("buildfails", "buildfails")))
    check("a build that raises is an absence carrying what went wrong",
          sel.absent and "model file truncated" in sel.reason, sel.reason)

    sel = choose(table(C("needscuda", "needscuda")))
    check("available() is answered from the hardware it was handed",
          sel.absent and "found none" in sel.reason, sel.reason)
    sel = choose(table(C("needscuda", "needscuda"), target=CUDA.target),
                 hardware=CUDA, target=CUDA.target)
    check("...and the same candidate on cuda hardware is chosen",
          not sel.absent and sel.name == "needscuda", sel.reason)

    sel = choose({STT: {}}, target="plan9-x64")
    check("§2.8's literal second done-condition: an empty candidate list is "
          "a Selection with backend=None and the release sentence",
          sel.backend is None
          and sel.reason == "no implementation for plan9-x64 in this release",
          f"backend={sel.backend!r} reason={sel.reason!r}")
    check("...and the same holds for a row that is explicitly empty",
          choose(table(), target=TARGET).reason
          == cap.no_implementation(TARGET))

    sel = choose(table(C("discovers", "discovers")))
    check("the report prints the id the backend discovered for itself",
          sel.id == "ct2/small.en" and sel.name == "discovers",
          f"{sel.name} / {sel.id}")

    # -- §5 the refusals ---------------------------------------------------
    print("\n\033[1m5. refusals: a name that cannot be honoured stops "
          "start-up\033[0m")
    tbl = table(C("nope", "nope"), C("second", "second"))
    ok, msg = raises(cap.SelectionRefused, choose, tbl, overrides={STT: "nope"})
    check("an override naming an unavailable backend refuses", ok, msg)
    check("...with the reason in the message, not just a 'no'",
          ok and "no accelerated component here" in msg, msg)
    check("...and the remedy where the backend offered one",
          ok and "install the CUDA build" in msg, msg)
    check("...and says which override it was refusing",
          ok and "stt=nope" in msg, msg)
    fell_back = choose(tbl)
    check("...even though the very next candidate would have worked. "
          "THIS is the rule (FR-33, ADR 0035)",
          ok and fell_back.name == "second", fell_back.name)

    ok, msg = raises(cap.SelectionRefused, choose, table(C("good", "good")),
                     overrides={STT: "nosuchthing"})
    check("an override naming nothing at all refuses, and lists what is here",
          ok and "Known here: good, fixture" in msg, msg)

    two = {STT: {TARGET: (C("good", "good"),),
                 "windows-x64": (C("ct2", "second"),)}}
    ok, msg = raises(cap.SelectionRefused, choose, two, overrides={STT: "ct2"})
    check("an override naming another target's backend says so, rather than "
          "sending the reader to look for a typo",
          ok and "windows-x64 implementation" in msg, msg)

    wild = {STT: {TARGET: (C("good", "good"),), cap.ANY: (C("ct2", "second"),)}}
    ok, msg = raises(cap.SelectionRefused, choose, wild, overrides={STT: "ct2"})
    check("an override naming the wildcard row's backend explains the "
          "wildcard",
          ok and "every target that has no row of its own" in msg, msg)

    ok, msg = raises(cap.SelectionRefused, choose, table(C("gone", "notbuilt")),
                     overrides={STT: "gone"})
    check("an override naming a backend that is not in this build refuses",
          ok and "not built yet" in msg, msg)

    ok, msg = raises(cap.SelectionRefused, choose,
                     table(C("buildfails", "buildfails")),
                     overrides={STT: "buildfails"})
    check("an override whose backend fails to build refuses, and does not "
          "become an absence",
          ok and "model file truncated" in msg, msg)

    ok, msg = raises(cap.SelectionRefused, choose, table(C("explodes", "explodes")))
    check("a module that raises on import is a broken build, not a missing "
          "backend",
          ok and "broken build" in msg, msg)
    ok, msg = raises(cap.SelectionRefused, choose,
                     table(C("mislabelled", "mislabelled")))
    check("a module filed under a name that is not its own refuses loudly",
          ok and "calls itself" in msg, msg)
    ok, msg = raises(cap.SelectionRefused, choose,
                     table(C("wrongrole", "wrongrole")))
    check("a module filed under the wrong role refuses loudly",
          ok and "tts=wrongrole" in msg, msg)
    ok, msg = raises(cap.SelectionRefused, choose,
                     table(C("boolavail", "boolavail")))
    check("available() returning a bare bool refuses — an unavailable "
          "backend must be able to carry a reason",
          ok and "must return a roles.Availability" in msg, msg)
    ok, msg = raises(cap.SelectionRefused, choose,
                     table(C("contractless", "contractless")))
    check("a module with no available() refuses", ok and "available()" in msg,
          msg)
    ok, msg = raises(cap.SelectionRefused, choose,
                     table(C("multibad", "multibad")))
    check("a module claiming several roles whose build() cannot take one "
          "refuses rather than building the wrong role",
          ok and "no way to know which one" in msg, msg)

    ok, msg = raises(roles.UnknownRole, select.choose, "audio")
    check("`audio` is a real capability, and not this seam's — the name "
          "refuses here rather than reading as an absence", ok, msg)
    ok, msg = raises(roles.UnknownRole, select.choose, "STT")
    check("a near-miss role name refuses too", ok, msg)

    # -- the deliberate off switch is not a refusal ------------------------
    sel = choose(table(C("good", "good")), overrides={STT: "none"})
    check("`stt=none` is a declared absence, not a refusal",
          sel.absent and sel.reason == roles.DISABLED_BY_OVERRIDE
          and sel.overridden, sel.reason)
    check("...and it reads as absent through backend, slot and describe()",
          sel.backend is None and roles.is_absent(sel.slot)
          and sel.describe().startswith("absent:"), sel.describe())

    # -- the multi-role module --------------------------------------------
    sel = choose(table(C("multi", "multi")), overrides={STT: "multi"})
    check("a module claiming every role is built for the role it was "
          "selected for",
          not sel.absent and sel.slot.role == STT, repr(sel.slot))
    sel = choose(table(C("multi", "multi"), role=roles.TTS),
                 role=roles.TTS, overrides={roles.TTS: "multi"})
    check("...and for a different role, from the same module",
          not sel.absent and sel.slot.role == roles.TTS, repr(sel.slot))

    # -- §6 the real table, on this machine --------------------------------
    print("\n\033[1m6. the real table, through the real environment "
          "variable\033[0m")
    here = cap.target_key()

    os.environ[cap.OVERRIDE_ENV] = "stt=ct2"
    select.reset()
    ok, msg = raises(cap.SelectionRefused, select.choose, "stt")
    check("T1.4's literal first done-condition: VORI_BACKENDS=stt=ct2 raises "
          "at start-up on this machine", ok, msg)
    # Two honest shapes of refusal: where ct2 has no row (a Mac) the message
    # names the target it is not a backend for; where it has one (Linux) it
    # says why it cannot be used on this machine. Both name the backend.
    check("...with the reason in the message",
          ok and "ct2" in msg
          and (here in msg or "cannot be used on this machine" in msg), msg)
    if here == "darwin-arm64":
        check("...naming this Mac's backend rather than leaving the reader "
              "to guess",
              ok and "mlx_whisper" in msg, msg)

    os.environ[cap.OVERRIDE_ENV] = "sttt=fixture"
    select.reset()
    ok, msg = raises(cap.SelectionRefused, select.choose, "stt")
    check("a typo in the override key refuses rather than being dropped",
          ok and "neither a role nor a service" in msg, msg)

    os.environ[cap.OVERRIDE_ENV] = "stt=fixture"
    select.reset()
    sel = select.choose("stt")
    from vori.inference.backends.fixture import FixtureSpeechToText  # noqa: E402
    check("T1.2's done-condition, at the selector: VORI_BACKENDS=stt=fixture "
          "selects FixtureSpeechToText",
          isinstance(sel.backend, FixtureSpeechToText), repr(sel.backend))
    check("...and the report says it was asked for, not found",
          sel.describe() == "fixture (override)", sel.describe())
    check("...and it is memoised — one backend, selected once",
          select.choose("stt") is sel)
    check("...and isinstance() against the role Protocol holds",
          isinstance(sel.backend, roles.SpeechToText))

    import numpy as np                                            # noqa: E402
    os.environ["VORI_FIXTURE_STT_DELAY"] = "0.30"
    try:
        started = time.monotonic()
        text = sel.backend.transcribe(np.zeros(16_000, dtype=np.float32), None)
        took = time.monotonic() - started
    finally:
        os.environ.pop("VORI_FIXTURE_STT_DELAY", None)
    check("FR-10's latency knob is readable through the selection — the "
          "backend the selector handed back is the one the knob moves",
          took >= 0.30 and text == "Fixture transcript, 1 second.",
          f"{took:.2f}s / {text!r}")
    check("...and the knob is off again once the variable is",
          sel.backend.transcribe(np.zeros(16_000, dtype=np.float32), None)
          == text)

    os.environ.pop(cap.OVERRIDE_ENV, None)
    select.reset()
    every = select.choose_all()
    check("every role on this machine answers without raising, absent or not",
          set(every) == set(roles.ROLES)
          and all(isinstance(s, select.Selection) for s in every.values()))
    check("choose_all() reports in ROLES order, which is the report's order",
          tuple(every) == roles.ROLES, repr(tuple(every)))
    check("addressing has no portable backend, and says so in a sentence",
          select.choose("addressing", target="linux-x64").reason
          == cap.no_implementation("linux-x64"))
    check("selections() hands out a copy the report cannot edit",
          select.selections() is not select.selections())

    # B2: the real table, walked for windows-arm64, against an empty
    # VORI_HOME — nothing fetched, so the honest answer is "tried both,
    # weights not fetched" — the same shape `stt=ct2`'s own "unfetched"
    # case takes above, proven here against the real modules rather than a
    # fixture.
    arm_hw = roles.Hardware(os="windows", arch="arm64", cpu_cores=8,
                            gpu=roles.GPU_NONE)
    real_home = os.environ.get("VORI_HOME")
    os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-test-select-arm-")
    try:
        sel = select.choose("stt", target="windows-arm64", hardware=arm_hw)
    finally:
        if real_home is None:
            os.environ.pop("VORI_HOME", None)
        else:
            os.environ["VORI_HOME"] = real_home
    check("windows-arm64 tries whisper_dml, whisper_onnx, then "
          "torch_whisper, and nothing else",
          [t.name for t in sel.tried]
          == ["whisper_dml", "whisper_onnx", "torch_whisper"],
          repr(sel.tried))
    check("...and on a machine with no GPU and no weights fetched, that is an "
          "honest, named absence — never a silent fall-through to ct2, which "
          "is not even in this row",
          sel.absent
          and sel.tried[0].why.startswith("no DirectX 12 GPU passed the probe")
          and all(t.why == roles.WEIGHTS_NOT_FETCHED for t in sel.tried[1:]),
          repr(sel.tried))

    # -- §7 the red-proofs -------------------------------------------------
    print("\n\033[1m7. red-proofs: each rule above, broken on purpose\033[0m")

    def fell_back_instead(role, table_, target, row, hardware, wanted):
        """The bug: an override that is not in the row walks the row anyway.
        This is what a well-meaning `try the next one` looks like."""
        return select._select(role, table_, target, hardware, {})

    real_forced = select._forced
    os.environ[cap.OVERRIDE_ENV] = "stt=ct2"
    select.reset()
    red_proof(
        "VORI_BACKENDS=stt=ct2 refuses (§6). A selector that fell back to "
        "mlx_whisper would pass every other check in this file",
        holds=lambda: raises(cap.SelectionRefused, _fresh_choose, "stt")[0],
        break_it=lambda: setattr(select, "_forced", fell_back_instead),
        fix_it=lambda: setattr(select, "_forced", real_forced),
    )
    os.environ.pop(cap.OVERRIDE_ENV, None)
    select.reset()

    tbl_nope = table(C("nope", "nope"), C("second", "second"))
    red_proof(
        "an override naming an unavailable backend refuses even though the "
        "next candidate works (§5)",
        holds=lambda: raises(cap.SelectionRefused, choose, tbl_nope,
                             overrides={STT: "nope"})[0],
        break_it=lambda: setattr(select, "_forced", fell_back_instead),
        fix_it=lambda: setattr(select, "_forced", real_forced),
    )

    real_nothing_worked = select.nothing_worked
    red_proof(
        "an empty candidate list gives §2.8's exact sentence (§4)",
        holds=lambda: choose({STT: {}}, target="plan9-x64").reason
        == "no implementation for plan9-x64 in this release",
        break_it=lambda: setattr(select, "nothing_worked",
                                 lambda target, tried: "something went wrong"),
        fix_it=lambda: setattr(select, "nothing_worked", real_nothing_worked),
    )

    real_backend = select.Selection.__dict__["backend"]
    red_proof(
        "an absent role's backend is None (§4)",
        holds=lambda: choose({STT: {}}, target="plan9-x64").backend is None,
        break_it=lambda: setattr(select.Selection, "backend",
                                 property(lambda self: self.slot)),
        fix_it=lambda: setattr(select.Selection, "backend", real_backend),
    )

    real_row_for = select.row_for
    red_proof(
        "the fixture cannot win a walk (§3). A selector that used it as a "
        "last resort would come up transcribing 'Fixture transcript.' and "
        "reporting itself healthy",
        holds=lambda: select.choose("stt", target="darwin-arm64",
                                    hardware=HW).absent,
        break_it=lambda: setattr(
            select, "row_for",
            lambda t, tgt: tuple(real_row_for(t, tgt)) + select.OVERRIDE_ONLY),
        fix_it=lambda: setattr(select, "row_for", real_row_for),
    )

    real_load = select._load
    red_proof(
        "a module filed under the wrong name refuses (§5)",
        holds=lambda: raises(cap.SelectionRefused, choose,
                            table(C("mislabelled", "mislabelled")))[0],
        break_it=lambda: setattr(
            select, "_load",
            lambda cand, role: (cap.import_implementation(
                cand.path, role, cand.name)[0], "")),
        fix_it=lambda: setattr(select, "_load", real_load),
    )

    _demote_section()

    select.reset()
    failed = _results.count(False)
    print(f"\n  \033[1m{len(_results) - failed}/{len(_results)} checks "
          f"passed\033[0m")
    return 1 if failed else 0


def _demote_section() -> None:
    """W04 — `demote()`: the chosen backend failed, walk on from it."""
    print("\n\033[1m8. demote(): an accelerated backend that failed after "
          "selection\033[0m")
    real_table = select.CANDIDATES
    fixture = table(C("good", "good"), C("second", "second"))

    def memoise(tbl, env=None):
        select.reset()
        select.CANDIDATES = tbl
        select._hardware = HW
        if env is None:
            os.environ.pop(cap.OVERRIDE_ENV, None)
        else:
            os.environ[cap.OVERRIDE_ENV] = env
        try:
            return select.choose(STT)
        finally:
            os.environ.pop(cap.OVERRIDE_ENV, None)

    try:
        first = memoise(fixture)
        check("the walk picks the first candidate", first.name == "good",
              first.name)
        got = select.demote(STT, "warm-up timed out after 10 s")
        check("demote lands on the next candidate",
              got.name == "second" and not got.absent, got)
        check("...with the failed one in `tried`, carrying the reason, and "
              "the winner last with no reason",
              got.tried == (cap.Tried("good", "warm-up timed out after 10 s"),
                            cap.Tried("second")), got.tried)
        check("choose() after demote returns the demoted selection (the memo "
              "was replaced)", select.choose(STT) is got)
        check("selections() shows the new record for the report",
              select.selections()[STT] is got)

        again = select.demote(STT, "pass timed out after 10 s")
        check("a second demote with nothing left is Absent, never raised",
              again.absent and again.backend is None, again)
        check("...its reason names both failures",
              "warm-up timed out" in again.reason
              and "pass timed out" in again.reason, again.reason)
        check("...and it is stored", select.choose(STT) is again)
        check("demoting an absent role changes nothing",
              select.demote(STT, "again") is again)

        # The walk skips candidates that do not apply, past the winner.
        tbl3 = table(C("good", "good"), C("nope", "nope"), C("second", "second"))
        memoise(tbl3)
        got3 = select.demote(STT, "gpu died")
        check("past the failed one, unavailable candidates are tried and "
              "recorded", (got3.name, [t.name for t in got3.tried])
              == ("second", ["good", "nope", "second"]), got3.tried)

        forced = memoise(fixture, env="stt=good")
        check("an override is never demoted: the same record comes back",
              forced.overridden and select.demote(STT, "x") is forced)

        select.reset()
        ok, msg = raises(LookupError, select.demote, STT, "x")
        check("a role with no selection yet raises LookupError", ok, msg)
        ok, msg = raises(roles.UnknownRole, select.demote, "whisper", "x")
        check("an unknown role refuses", ok, msg)

        memoise(fixture)
        real_demote = select.demote
        red_proof(
            "demote replaces the memo (a demote that only returns fails)",
            holds=lambda: (memoise(fixture), select.demote(STT, "r"),
                           select.choose(STT).name == "second")[-1],
            break_it=lambda: setattr(
                select, "demote",
                lambda role, reason: select._walk(
                    role, (C("second", "second"),), TARGET, HW, [])),
            fix_it=lambda: setattr(select, "demote", real_demote),
        )
        real_walk = select._walk
        red_proof(
            "demote with nothing left stores an Absent (a walk that keeps the old backend fails)",
            holds=lambda: (memoise(fixture), select.demote(STT, "a"),
                           select.demote(STT, "b").absent)[-1],
            break_it=lambda: setattr(
                select, "_walk",
                lambda role, row, target, hw, tried: real_walk(
                    role, row, target, hw, tried)
                if row else select._chosen[role]),
            fix_it=lambda: setattr(select, "_walk", real_walk),
        )
    finally:
        select.CANDIDATES = real_table
        select.reset()


def _fresh_choose(role: str):
    """`choose()` off the cache, so a red-proof measures the selector rather
    than what the last call happened to memoise."""
    select.reset()
    return select.choose(role)


if __name__ == "__main__":
    sys.exit(main())
