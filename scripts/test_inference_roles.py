#!/usr/bin/env python3
"""T1.1 — `vori/inference/roles.py`: the seam's shapes, pinned.

Four tasks build directly on this file (T1.2's fixture double, T1.3's move
of the seven Mac backends, T1.4's selector, T1.9's report), so a shape that
is wrong here is wrong in four places before anyone notices. This file is
what makes the shapes assertable rather than aspirational.

It proves, in order:

  §1  The module is a leaf of the import graph: standard library only, one
      relative import — `..capability`, the vocabulary shared with the
      platform seam — and `numpy` under `TYPE_CHECKING` and nowhere else.
      Then the real thing — a **subprocess** that imports
      `vori.inference.roles` and reports which inference runtimes ended up
      in `sys.modules`. That is T1.1's literal done-condition ("runs in an
      interpreter with torch, mlx and onnxruntime uninstalled") checked
      without having to uninstall anything.
  §2  Role identity and the door (ADR 0035): seven names, minted once, and
      an unrecognised name REFUSES instead of falling through to a default.
      Red-proved on near-misses — wrong case, a plausible synonym, the
      empty string, and `"audio"`, which is a real capability in this
      design but belongs to the platform seam, not this one.
  §3  Absence is a value: `Absent` carries a reason, refuses to exist
      without one, renders as the literal `"absent"` the measurement script
      already writes, and is TRUTHY so that `slot or fallback` can never
      silently widen past a declared absence. `Absent` is `capability.Absent`
      re-exported, not a second class, so `Absent.role` reads `.capability`
      and this seam's `Absent` and the platform seam's are one type.
  §4  `Availability` cannot say "no" without saying why; `Hardware.target`
      is the candidate table's key.
  §5  The seven Protocols, structurally: a conforming double satisfies
      `isinstance`, and one missing a single member does not. Both
      directions, because a protocol that everything satisfies pins
      nothing.
  §6  `Implementation` — the module-level contract T1.2/T1.3 write and
      T1.4 calls.
  §7  The budgets: one row per role, keys agreeing with rows, and the
      unbudgeted role answering `None` to `met()` rather than a vacuous
      `True`.

Run:  python scripts/test_inference_roles.py
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path
from typing import Iterator

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from vori import capability  # noqa: E402
from vori.inference import roles  # noqa: E402
from vori.inference.roles import (  # noqa: E402
    ABSENT,
    ASR_PASS_CEILING_S,
    BUDGETS,
    ROLES,
    Absent,
    Addressing,
    Availability,
    Backend,
    Budget,
    DecodeContract,
    Embedding,
    EndOfTurn,
    Fingerprint,
    Hardware,
    Implementation,
    RoleAbsent,
    SpeechToText,
    Synthesis,
    TextToSpeech,
    UnknownRole,
    VoiceActivity,
    WordTiming,
    budget_for,
    check_role,
    is_absent,
    no_implementation,
    reason_of,
    require,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
ROLES_PY = REPO_ROOT / "vori" / "inference" / "roles.py"

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got {got!r}, wanted {want!r}")


def check_raises(name: str, exc, fn, *args, contains: str = "", **kwargs) -> None:
    try:
        fn(*args, **kwargs)
    except exc as e:
        if contains and contains not in str(e):
            _results.append(False)
            print(f"{FAIL}  {name}")
            print(f"        raised {exc.__name__} but message lacked "
                  f"{contains!r}: {e}")
            return
        _results.append(True)
        print(f"{PASS}  {name}")
    except Exception as e:                                  # noqa: BLE001
        _results.append(False)
        print(f"{FAIL}  {name}")
        print(f"        raised {type(e).__name__}, wanted {exc.__name__}: {e}")
    else:
        _results.append(False)
        print(f"{FAIL}  {name}")
        print(f"        returned instead of raising {exc.__name__}")


# ---------------------------------------------------------------------------
print("\n\033[1m1. the module is a leaf: stdlib only, and no inference "
      "runtime reaches sys.modules\033[0m")

#: FR-1's list, verbatim from design §1 question 1.
FORBIDDEN = (
    "mlx", "mlx_whisper", "mlx_lm", "torch", "onnxruntime", "ctranslate2",
    "faster_whisper", "kokoro", "misaki", "silero_vad", "resemblyzer",
    "sentence_transformers", "huggingface_hub",
)


def _is_type_checking(test: ast.expr) -> bool:
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    if isinstance(test, ast.Attribute):
        return test.attr == "TYPE_CHECKING"
    return False


def _module_imports(path: Path) -> tuple[set[str], set[str], set[str]]:
    """(runtime top-level modules, type-checking-only ones, relative module
    names — e.g. `{"capability"}` for `from ..capability import X`)."""
    tree = ast.parse(path.read_text())
    guarded: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and _is_type_checking(node.test):
            for stmt in node.body:
                for sub in ast.walk(stmt):
                    guarded.add(id(sub))
    runtime: set[str] = set()
    typing_only: set[str] = set()
    relative: set[str] = set()
    for node in ast.walk(tree):
        names: set[str] = set()
        if isinstance(node, ast.Import):
            names = {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                relative.add(node.module or "")
                continue
            names = {(node.module or "").split(".")[0]}
        else:
            continue
        (typing_only if id(node) in guarded else runtime).update(names)
    return runtime, typing_only, relative


runtime_imports, guarded_imports, relative_imports = _module_imports(ROLES_PY)
# `__future__` is a compiler directive rather than a dependency; everything
# else has to be a name the interpreter ships with.
non_stdlib = sorted(
    runtime_imports - set(sys.stdlib_module_names) - {"__future__"})
check("every runtime import is standard library", non_stdlib, [])
check("numpy is imported under TYPE_CHECKING only",
      "numpy" in guarded_imports and "numpy" not in runtime_imports, True)
check("the only relative import is `capability` — the vocabulary shared "
      "with the platform seam, and it too is stdlib-only",
      relative_imports, {"capability"})
check("no inference runtime is named in any import, guarded or not",
      sorted((runtime_imports | guarded_imports) & set(FORBIDDEN)), [])

# The done-condition itself. A fresh interpreter, the real import, and a
# look at what came with it — proving the claim rather than inspecting the
# source and trusting it.
probe_src = (
    "import sys; import vori.inference.roles as r; "
    f"names = {FORBIDDEN!r} + ('numpy',); "
    "print(','.join(sorted(n for n in names if n in sys.modules)) or '-'); "
    "print(len(r.ROLES))"
)
probe = subprocess.run(
    [sys.executable, "-c", probe_src],
    cwd=str(REPO_ROOT), capture_output=True, text=True,
)
check("a fresh interpreter imports roles.py cleanly", probe.returncode, 0)
if probe.returncode == 0:
    loaded, role_count = probe.stdout.strip().splitlines()
    check("importing it pulls in no inference runtime, and not numpy either",
          loaded, "-")
    check("and it really did import — seven roles", role_count, "7")
else:
    _results.append(False)
    print(f"{FAIL}  import probe failed\n{probe.stderr}")


# ---------------------------------------------------------------------------
print("\n\033[1m2. role identity: seven names, and a name that does not "
      "resolve REFUSES (ADR 0035)\033[0m")

check("seven roles", len(ROLES), 7)
check("no duplicates", len(set(ROLES)), 7)
check("the names design §2.8's candidate table keys on", list(ROLES),
      ["stt", "tts", "vad", "turn", "addressing", "fingerprint", "embedding"])
check("the constants agree with the tuple",
      [roles.STT, roles.TTS, roles.VAD, roles.TURN, roles.ADDRESSING,
       roles.FINGERPRINT, roles.EMBEDDING], list(ROLES))
check("check_role returns the name so it can be used inline",
      check_role("stt"), "stt")

for bad, why in [
    ("STT", "wrong case"),
    ("speech", "a plausible synonym"),
    ("", "the empty string"),
    ("stt ", "a stray space, as an env override would produce"),
    ("audio", "a real capability — but the platform seam's, not this one's"),
]:
    check_raises(f"refuses {bad!r} ({why})", UnknownRole, check_role, bad,
                 contains="is not an inference role")

check_raises("the refusal lists what does exist", UnknownRole, check_role,
             "whisper", contains="fingerprint")


# ---------------------------------------------------------------------------
print("\n\033[1m3. absence is a value — honest, reasoned, and never "
      "falsy\033[0m")

gone = Absent(roles.ADDRESSING, no_implementation("windows-x64"))
check("the literal the measurement script writes", ABSENT, "absent")
check("§2.8's exact wording, so the report and Settings quote one sentence",
      no_implementation("windows-x64"),
      "no implementation for windows-x64 in this release")
check("§2.10's report shape", gone.as_report(),
      {"absent": "no implementation for windows-x64 in this release"})
check("the one-line form for the start-up panel", str(gone),
      "absent: no implementation for windows-x64 in this release")
check("is_absent sees it", is_absent(gone), True)
check("is_absent leaves a real backend alone", is_absent(object()), False)
check("reason_of reads it", reason_of(gone),
      "no implementation for windows-x64 in this release")
check("reason_of is None for a present backend", reason_of(object()), None)

# The pin that matters most: a declared absence must not evaporate in a
# truthiness test written for None, and `slot or wider` must not widen.
check("Absent is TRUTHY — `if slot:` cannot skip a declared absence",
      bool(gone), True)
check("`slot or fallback` cannot default wider", (gone or "fallback"), gone)

check_raises("an absence with no reason is refused (FR-8)", ValueError,
             Absent, roles.STT, "", contains="must say why")
check_raises("whitespace is not a reason", ValueError,
             Absent, roles.STT, "   ", contains="must say why")
check("Absent is capability.Absent, RoleAbsent is CapabilityAbsent, and "
      ".role reads .capability — one class, converged with the platform "
      "seam, not a second one that happens to agree",
      (Absent is capability.Absent
       and RoleAbsent is capability.CapabilityAbsent
       and gone.role == gone.capability),
      True)

check("the other two reasons are spelled once", roles.WEIGHTS_NOT_FETCHED,
      "weights not fetched")
check("and the override one", roles.DISABLED_BY_OVERRIDE,
      "disabled by configuration")


class _PresentSTT:
    id, device, tier = "fixture", "cpu", "turbo"
    contract = DecodeContract()

    def transcribe(self, audio, prompt):            # noqa: ANN001, D102
        return "hello"


present = _PresentSTT()
check("require() hands back a present backend", require(present, door="x"),
      present)
check_raises("require() refuses at the door, with the reason", RoleAbsent,
             require, gone, door="Ears.load",
             contains="Ears.load: addressing is absent")


# ---------------------------------------------------------------------------
print("\n\033[1m4. availability and the machine\033[0m")

check("yes()", bool(Availability.yes()), True)
check("no() carries the reason", Availability.no("mlx needs Apple silicon").reason,
      "mlx needs Apple silicon")
check("no() is falsy, so `if available(hw):` reads correctly",
      bool(Availability.no("nope")), False)
check("a hint is separate from a reason — the report prints one, the "
      "Settings row offers the other",
      Availability.no(roles.WEIGHTS_NOT_FETCHED, hint="run the fetch").hint,
      "run the fetch")
check_raises("a bare False is refused — unavailable must say why",
             ValueError, Availability, False, contains="must say why")
check_raises("and whitespace is not a why", ValueError,
             Availability, False, "  ", contains="must say why")

mac = Hardware(os="darwin", arch="arm64", cpu_cores=10, gpu=roles.GPU_APPLE)
win = Hardware(os="windows", arch="x64", cpu_cores=8, gpu=roles.GPU_NONE)
check("target is the candidate table's key", mac.target, "darwin-arm64")
check("and on the other target", win.target, "windows-x64")
check("the gpu vocabulary is spelled once",
      [roles.GPU_NONE, roles.GPU_APPLE, roles.GPU_CUDA, roles.GPU_DML],
      ["none", "apple", "cuda", "dml"])

# W01 — the accelerator vocabulary: shared by DirectML and CUDA, naming neither
for _name in ("ACCEL_PROBE_FIRST_TIMEOUT_S", "ACCEL_PROBE_TIMEOUT_S",
              "ACCEL_WARM_DEADLINE_S", "ACCEL_PASS_DEADLINE_S"):
    _v = getattr(roles, _name)
    check(f"{_name} is a positive float", isinstance(_v, float) and _v > 0, True)
    check(f"{_name} is exported", _name in roles.__all__, True)
check("a first probe gets longer than a repeat one",
      roles.ACCEL_PROBE_FIRST_TIMEOUT_S > roles.ACCEL_PROBE_TIMEOUT_S, True)
check("the warm deadline sits above the pass ceiling, so only a wedged "
      "device reaches it",
      roles.ACCEL_WARM_DEADLINE_S > ASR_PASS_CEILING_S, True)
_af = roles.AcceleratorFailed("warm-up timed out after 10 s")
check("AcceleratorFailed carries its reason",
      _af.verdict_reason, "warm-up timed out after 10 s")
check("...and its message is the same sentence", str(_af),
      "warm-up timed out after 10 s")
check("it is a RuntimeError, not an OSError or ImportError (Ears re-raises "
      "those for the CPU candidate)",
      (isinstance(_af, RuntimeError), isinstance(_af, (OSError, ImportError))),
      (True, False))
check("an empty reason still says something",
      roles.AcceleratorFailed("  ").verdict_reason, "accelerator failed")
check("AcceleratorFailed and GPU_DML are exported",
      {"AcceleratorFailed", "GPU_DML"} <= set(roles.__all__), True)
check("AcceleratorFailed's contract is provider-agnostic in code: no "
      "provider-specific attribute", [a for a in vars(_af) if a != "verdict_reason"
                                      and not a.startswith("_")], [])


# ---------------------------------------------------------------------------
print("\n\033[1m5. the seven Protocols, structurally — conforming doubles "
      "pass, and one missing member fails\033[0m")


def _synthesise(self, text: str, voice: str,
                speed: float) -> Iterator[Synthesis]:
    words = [WordTiming("a", 0.0, 0.1)] if self.has_word_timing else None
    yield Synthesis(audio=np.zeros(240, dtype=np.float32),
                    sample_rate=24_000, words=words)


def _embed(self, audio: np.ndarray, sr: int) -> np.ndarray | None:
    """Abstains on a clip shorter than a second — the `None` that means
    "no opinion", which is not the same value as an absent backend."""
    return None if len(audio) < sr else np.zeros(256, dtype=np.float32)


#: Each protocol's members and a conforming value for every one of them.
#: The table IS the assertion: a double built from the whole dict must
#: satisfy the protocol, and a double built from the dict minus any single
#: key must not. That sweeps every member in both directions, and it
#: fails loudly if a protocol gains or loses a member without this table
#: being updated alongside it.
SHAPES: list[tuple[type, dict]] = [
    (SpeechToText, {
        "id": "fixture", "device": "cpu", "tier": "turbo",
        "contract": DecodeContract(),
        "transcribe": lambda self, audio, prompt: "a transcript",
    }),
    (TextToSpeech, {
        "id": "fixture", "device": "cpu", "has_word_timing": True,
        "voices": ("af_heart",), "synthesise": _synthesise,
    }),
    (VoiceActivity, {
        "id": "fixture", "device": "cpu", "frame": 512,
        "probability": lambda self, frame: 0.5,
        "reset": lambda self: None,
    }),
    (EndOfTurn, {
        "id": "fixture", "device": "cpu",
        "p_finished": lambda self, features: 0.9,
    }),
    (Addressing, {
        "id": "fixture", "device": "cpu",
        "reply": lambda self, system, user, max_tokens: "ADDRESSED",
    }),
    (Fingerprint, {
        "id": "fixture", "device": "cpu", "embed": _embed,
    }),
    (Embedding, {
        "id": "fixture", "device": "cpu", "model": "all-MiniLM-L6-v2",
        "status": "ready",
        "encode": lambda self, texts: np.zeros((len(texts), 384), np.float32),
    }),
]


SHAPE = {proto: members for proto, members in SHAPES}


def double(members: dict, **overrides) -> object:
    return type("Double", (), {**members, **overrides})()


for proto, members in SHAPES:
    check(f"a conforming double satisfies {proto.__name__}",
          isinstance(double(members), proto), True)
    check(f"and a {proto.__name__} is a Backend (id + device)",
          isinstance(double(members), Backend), True)

# The other direction, for every member. Without it the protocols assert
# nothing: one that every object satisfies is decoration.
for proto, members in SHAPES:
    for drop in members:
        short = {k: v for k, v in members.items() if k != drop}
        check(f"{proto.__name__} rejects a double missing {drop!r}",
              isinstance(double(short), proto), False)

check("the roles do not collide — an STT double is not a TextToSpeech",
      isinstance(double(SHAPE[SpeechToText]), TextToSpeech), False)
check("nor is a bare object a Backend", isinstance(object(), Backend), False)

print("\n  \033[2mresult types\033[0m")
one = next(iter(double(SHAPE[TextToSpeech]).synthesise("a", "af_heart", 1.0)))
check("a timed backend yields WordTiming records",
      isinstance(one.words, list) and isinstance(one.words[0], WordTiming),
      True)
check("chunk-relative, so mouth.py's offset walk stays correct",
      one.words[0].start_s, 0.0)
check("the sample rate is stated, never assumed", one.sample_rate, 24_000)
check("end_s may be None — Kokoro's end_ts is nullable",
      WordTiming("a", 0.1, None).end_s, None)

untimed = double(SHAPE[TextToSpeech], has_word_timing=False)
none_timed = next(iter(untimed.synthesise("a", "af_heart", 1.0)))
check("a timing-less backend yields words=None (FR-5's degrade)",
      none_timed.words, None)
check("which is a different fact from an empty list — 'no word clock on "
      "this machine' vs 'no anchors in this chunk'",
      none_timed.words is None and one.words != [], True)

contract = DecodeContract()
check("FR-4's greedy default", (contract.greedy, contract.temperature),
      (True, 0.0))
check("no conditioning on previous text — it is what stops the "
      "repetition loops", contract.condition_on_previous_text, False)
check("the truncation rule is data, not lore", contract.prompt_keep, "tail")
check("the prompt budget is config.py:54-56's measured number",
      contract.prompt_max_tokens, 223)
check("the minimum clip ears.py:2054 already enforces",
      contract.min_clip_s, 0.2)

check("fingerprint None is abstain, not absence — and a short clip is "
      "exactly when it happens",
      double(SHAPE[Fingerprint]).embed(np.zeros(100, np.float32), 16_000),
      None)


# ---------------------------------------------------------------------------
print("\n\033[1m6. the module contract T1.4 calls and T1.2/T1.3 write\033[0m")


class FakeImplementation:
    """Shaped like a `backends/*.py` module: T1.4 imports the module named
    in its candidate table and finds exactly these four names on it."""

    id = "mlx_whisper"
    role = roles.STT

    @staticmethod
    def available(hardware: Hardware) -> Availability:
        if hardware.target != "darwin-arm64":
            return Availability.no(
                f"mlx has no build for {hardware.target}")
        return Availability.yes()

    @staticmethod
    def build() -> Backend:
        return double(SHAPE[SpeechToText])


impl = FakeImplementation()
check("a backend module satisfies Implementation", isinstance(impl, Implementation),
      True)
check("its role claim is a real role", check_role(impl.role), "stt")
check("available() says yes on the target it is listed for",
      bool(impl.available(mac)), True)
check("and says why, not just no, off it", impl.available(win).reason,
      "mlx has no build for windows-x64")
check("build() returns something satisfying its role's Protocol",
      isinstance(impl.build(), SpeechToText), True)

incomplete = type("NoBuild", (), {"id": "x", "role": "stt",
                                  "available": staticmethod(lambda hw: None)})()
check("a module missing build() does not satisfy Implementation",
      isinstance(incomplete, Implementation), False)


# ---------------------------------------------------------------------------
print("\n\033[1m7. the budgets — module data, one row per role, and no "
      "vacuous ticks\033[0m")

check("a budget for every role", sorted(BUDGETS), sorted(ROLES))
check("every row names its own role",
      all(k == v.role for k, v in BUDGETS.items()), True)
check("every row is a Budget",
      all(isinstance(v, Budget) for v in BUDGETS.values()), True)
check("every budgeted row cites the measurement it came from",
      [r for r, b in BUDGETS.items()
       if b.seconds is not None and not b.source.strip()], [])

check("§2.1's ASR pass", BUDGETS["stt"].seconds, 0.70)
check("§2.2's first chunk", BUDGETS["tts"].seconds, 1.20)
check("§2.3's frame", BUDGETS["vad"].seconds, 0.010)
check("and it is averaged over 100 frames, not one", BUDGETS["vad"].samples, 100)
check("§2.4's inference", BUDGETS["turn"].seconds, 0.050)
check("§2.5's verdict", BUDGETS["addressing"].seconds, 0.250)
check("§2.6's embed", BUDGETS["fingerprint"].seconds, 0.150)
check("§2.9's ceiling — live partial off, and the tier drop, at one number",
      ASR_PASS_CEILING_S, 2.0)

stt_budget = BUDGETS["stt"]
check("met() on a pass inside budget", stt_budget.met(0.37), True)
check("met() on a pass outside it", stt_budget.met(1.31), False)
check("met() at the boundary is met", stt_budget.met(0.70), True)
check("ratio() is §2.9's MISSED multiplier",
      round(stt_budget.ratio(1.40), 2), 2.0)

unbudgeted = BUDGETS["embedding"]
check("the one role with no budget says so", unbudgeted.seconds, None)
check("and says why", bool(unbudgeted.why_unbudgeted.strip()), True)
check("met() answers None, never a vacuous True", unbudgeted.met(99.0), None)
check("ratio() likewise", unbudgeted.ratio(99.0), None)

check("budget_for() resolves a role", budget_for("turn").seconds, 0.050)
check_raises("budget_for() refuses an unknown role rather than answering "
             "'no budget'", UnknownRole, budget_for, "audio")
check_raises("a budget row for a role that does not exist is refused",
             UnknownRole, Budget, "whisper", 1.0, "a pass")
check_raises("an unbudgeted row with no explanation is refused",
             ValueError, Budget, roles.STT, None, "a pass",
             contains="does not say why")
check_raises("a non-positive budget is refused", ValueError,
             Budget, roles.STT, 0.0, "a pass")


print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
