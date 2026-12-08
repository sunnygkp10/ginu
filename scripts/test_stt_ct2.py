#!/usr/bin/env python3
"""T4.1 — `vori/inference/backends/stt_ct2.py`: the non-Mac STT backend.

Every check here runs without faster-whisper installed and without a real
CTranslate2 model on disk — this machine has neither, and that absence is
itself the first thing worth proving: `available()` must read as an honest
"not installed" rather than raising, exactly the way it will read on a bare
Linux checkout before anyone has run `uv sync`.

What a real transcription pass would prove — that the model actually loads
and says the right words — this file cannot: that needs faster-whisper, a
converted CTranslate2 model on disk, and a CPU to run it on, none of which
exist in this worktree. Everything below is what the two Mac-only test
scripts already prove about `stt_mlx_whisper.py` translated to what is
checkable without the runtime: the module's own contract with `select.py`
and `roles.py`, the decode arguments carried verbatim by AST (the same
technique `scripts/test_inference_backends.py` §4 uses on the Mac file),
and the two failure modes `available()` has to report honestly — the
library missing, and the weights missing.

Run:  python3 scripts/test_stt_ct2.py
"""
from __future__ import annotations

import ast
import importlib
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.inference import roles, select  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_FILE = REPO_ROOT / "vori" / "inference" / "backends" / "stt_ct2.py"

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got {got!r}, wanted {want!r}")


# ---------------------------------------------------------------------------
print("\n\033[1m1. filed in the candidate table under its own name\033[0m")

import vori.inference.backends.stt_ct2 as ct2  # noqa: E402

row = select.CANDIDATES[roles.STT][select.ANY]
cand = next((c for c in row if c.module == "stt_ct2"), None)
check("select.CANDIDATES has a stt_ct2 row for the wildcard target",
      cand is not None)
if cand is not None:
    check("the module's id matches the name it is filed under",
          ct2.id, cand.name)
check("it claims the stt role", ct2.role, roles.STT)


# ---------------------------------------------------------------------------
print("\n\033[1m2. available() is honest when faster-whisper is not "
      "installed\033[0m")

# This is not a mock standing in for a red-proof — this machine genuinely
# has no faster-whisper, so this is the real path `available()` takes on
# every Mac in this fleet today. Breaking the red-proof would mean deleting
# the find_spec check entirely and letting `available()` fall through to
# the weights probe, which is exactly the "ImportError out of the middle of
# faster_whisper" `stt_mlx_whisper.py`'s own docstring says an available()
# exists to avoid.
import importlib.util as _ilu

# A Mac has no faster-whisper; a Linux box with requirements-linux.txt
# installed has the real one. Either way §2 must see it absent, so it is
# hidden the way the import system itself hides a module: a None entry in
# sys.modules makes find_spec answer None. Undone at the end of §2.
_had_fw = "faster_whisper" in sys.modules
_prior_fw = sys.modules.get("faster_whisper")
sys.modules["faster_whisper"] = None
_real_missing = _ilu.find_spec("faster_whisper") is None
check("faster-whisper reads as absent for this section "
      "(hidden if installed; if this ever goes red, the fixture is wrong)",
      _real_missing, True)

hw = roles.Hardware(os="linux", arch="x64", cpu_cores=8, gpu=roles.GPU_NONE)
avail = ct2.available(hw)
check("available() answers a roles.Availability, never a bare bool/raise",
      isinstance(avail, roles.Availability), True)
check("...and it is a clean 'no', not an exception out of find_spec",
      bool(avail), False)
check("...naming the missing library, not a generic failure",
      "faster-whisper" in avail.reason, True)

if _had_fw:
    sys.modules["faster_whisper"] = _prior_fw
else:
    sys.modules.pop("faster_whisper", None)


# ---------------------------------------------------------------------------
print("\n\033[1m3. available() reports WEIGHTS_NOT_FETCHED, not a crash, "
      "when the model directory is empty\033[0m")


class _FakeSpec:
    """Enough of `importlib.machinery.ModuleSpec` for `find_spec` to return
    truthy without faster-whisper needing to actually import."""


_fake_module = type(sys)("faster_whisper")
_fake_module.__spec__ = _FakeSpec()
sys.modules["faster_whisper"] = _fake_module
try:
    check("find_spec sees the injected stub (proves the fixture works "
          "before trusting what it measures)",
          _ilu.find_spec("faster_whisper") is not None, True)

    with tempfile.TemporaryDirectory(prefix="vori-ct2-test-") as tmp:
        old_home = os.environ.get("VORI_HOME")
        os.environ["VORI_HOME"] = tmp
        try:
            empty_avail = ct2.available(hw)
            check("an empty/missing model directory reads as "
                  "WEIGHTS_NOT_FETCHED, not an exception",
                  isinstance(empty_avail, roles.Availability)
                  and not empty_avail.ok
                  and empty_avail.reason == roles.WEIGHTS_NOT_FETCHED,
                  True)

            model_dir = ct2._model_dir(ct2._resolve_tier())
            model_dir.mkdir(parents=True, exist_ok=True)
            (model_dir / "model.bin").write_bytes(b"not a real model")
            present_avail = ct2.available(hw)
            check("a non-empty model directory (weights present) is yes, "
                  "with faster-whisper importable",
                  bool(present_avail), True)
        finally:
            if old_home is None:
                os.environ.pop("VORI_HOME", None)
            else:
                os.environ["VORI_HOME"] = old_home
finally:
    del sys.modules["faster_whisper"]


# ---------------------------------------------------------------------------
print("\n\033[1m4. _resolve_tier() defaults to turbo, the same default "
      "tier.decide() gives a fresh machine\033[0m")

with tempfile.TemporaryDirectory(prefix="vori-ct2-tier-test-") as tmp:
    old_home = os.environ.get("VORI_HOME")
    os.environ["VORI_HOME"] = tmp
    try:
        from vori.inference import tier as tier_mod

        check("no local.json on this machine yet -> tier.read() is None",
              tier_mod.read() is None, True)
        check("...and this backend's own default is tier.TURBO, matching "
              "tier.decide()'s REASON_NO_MEASUREMENT verdict",
              ct2._resolve_tier(), tier_mod.TURBO)
    finally:
        if old_home is None:
            os.environ.pop("VORI_HOME", None)
        else:
            os.environ["VORI_HOME"] = old_home


# ---------------------------------------------------------------------------
print("\n\033[1m5. the constructed object's shape, without loading a "
      "model\033[0m")

# Ct2STT.__init__ never imports faster_whisper or touches the network — only
# _load() (first transcribe() call) does, guarded by its own lock — so this
# is safe to build directly.
stt = ct2.Ct2STT(model_dir=Path("/nonexistent/for/this/check"))
check("carries the module's id", stt.id, "ct2")
check("declares itself CPU (no CUDA candidate exists in this build)",
      stt.device, "cpu")
check("the tier is one of the two §2.9 names", stt.tier in ("turbo", "small"), True)
check("a fresh instance has not touched faster_whisper yet",
      stt._whisper, None)

contract = stt.contract
check("the contract is language en, matching stt_mlx_whisper.py's",
      contract.language, "en")
check("...greedy — beam_size=1/best_of=1 below is what makes that true",
      contract.greedy, True)
check("...temperature 0.0, no fallback ladder",
      contract.temperature, 0.0)
check("...no conditioning on previous text",
      contract.condition_on_previous_text, False)
check("...tail-keep prompt truncation, the same rule both backends share",
      contract.prompt_keep, "tail")


# ---------------------------------------------------------------------------
print("\n\033[1m6. the decode call carries every kwarg literally, by AST — "
      "not by trusting the docstring above\033[0m")

source = ast.parse(BACKEND_FILE.read_text())
calls = [n for n in ast.walk(source)
         if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
         and n.func.attr == "transcribe"]
check("there is exactly one transcribe call in the backend", len(calls), 1)

if calls:
    call = calls[0]
    kwargs = {k.arg: k.value for k in call.keywords}
    check("it passes audio as the one positional argument",
          len(call.args), 1)
    check("...and all the decode kwargs — the Mac's five, plus the ones "
          "faster-whisper needs to be told to be greedy",
          sorted(kwargs),
          ["beam_size", "best_of", "condition_on_previous_text",
           "hallucination_silence_threshold", "initial_prompt", "language",
           "log_prob_threshold", "no_speech_threshold", "temperature",
           "vad_filter"])
    check("beam_size is the literal 1 — faster-whisper's own default is "
          "5, and this is the check that catches a silent drift back "
          "toward beam search",
          kwargs.get("beam_size") and kwargs["beam_size"].value, 1)
    check("best_of is the literal 1, matching beam_size",
          kwargs.get("best_of") and kwargs["best_of"].value, 1)
    check("language is the literal 'en', and the contract agrees",
          (kwargs["language"].value, contract.language), ("en", "en"))
    check("condition_on_previous_text is literal False, and the contract "
          "agrees",
          (kwargs["condition_on_previous_text"].value,
           contract.condition_on_previous_text), (False, False))
    check("temperature is the tuple (0.0, 0.2): greedy first, one "
          "repetition-triggered re-decode, and the contract agrees",
          (tuple(e.value for e in kwargs["temperature"].elts),
           (contract.temperature, contract.fallback_temperature)),
          ((0.0, 0.2), (0.0, 0.2)))
    check("log_prob_threshold is -1.0 so low-confidence decodes are rejected",
          ast.literal_eval(kwargs["log_prob_threshold"]), -1.0)
    check("no_speech_threshold is 0.6, vad_filter is on, and silence "
          "longer than 2 s cannot host a hallucination",
          (kwargs["no_speech_threshold"].value, kwargs["vad_filter"].value,
           kwargs["hallucination_silence_threshold"].value), (0.6, True, 2))
    check("initial_prompt is the caller's rendered prompt, not built here",
          isinstance(kwargs["initial_prompt"], ast.Name), True)


# ---------------------------------------------------------------------------
print("\n\033[1m7. no runtime import at module scope\033[0m")

RUNTIMES = {"faster_whisper", "ctranslate2", "torch"}


def _module_scope_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    found: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            found |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module.split(".")[0])
    return found


check("stt_ct2.py defers its runtime import into a function body",
      sorted(_module_scope_imports(BACKEND_FILE) & RUNTIMES), [])


# ---------------------------------------------------------------------------
print("\n\033[1m8. importing the backend module costs nothing — it does "
      "not pull faster-whisper into sys.modules\033[0m")

importlib.reload(ct2)
check("faster_whisper is not in sys.modules merely from importing the "
      "backend", "faster_whisper" in sys.modules, False)


print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
