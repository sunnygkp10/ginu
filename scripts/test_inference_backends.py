#!/usr/bin/env python3
"""T1.3 — the moved Mac backends conform to the roles they claim.
T1.3 moves seven paragraphs out of six above-seam modules and into
`vori/inference/backends/`. Its own done-condition is T0.3's corpus pass
against T0.5's baseline transcripts, and **neither of those exists yet** —
This phase lands on code merit and lets
T1.11, which already owns re-proving no drift, carry the reproduce-the-
before proof. Nothing here fakes a corpus pass or invents a baseline.

What it does instead is the part a corpus pass would never have covered
anyway: that each moved module satisfies `roles.Implementation`, that the
object it builds satisfies its role's Protocol, and that the handful of
numbers the design says must survive the move verbatim actually did — the
mlx-whisper decode kwargs, Kokoro's `device="cpu"`, Silero's 512-sample
frame, the ONNX telemetry kill.

Both directions matter. A Protocol that everything satisfies pins nothing,
so §1 red-proves the check itself against a deliberately incomplete
double before trusting it on the real modules.

Run:  python scripts/test_inference_backends.py
"""
from __future__ import annotations

import ast
import importlib.util
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.inference import roles, select  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKENDS = REPO_ROOT / "vori" / "inference" / "backends"

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got {got!r}, wanted {want!r}")


#: The roles T1.3 has landed a Mac backend for, in `roles.ROLES` order, with
#: the Protocol each one must satisfy. A row is added here by the commit
#: that lands the module, so this file is the ledger of how far T1.3 has
#: got as well as the check on it.
LANDED: dict[str, type] = {
    roles.STT: roles.SpeechToText,
    roles.TTS: roles.TextToSpeech,
    roles.VAD: roles.VoiceActivity,
    roles.TURN: roles.EndOfTurn,
    roles.ADDRESSING: roles.Addressing,
    roles.FINGERPRINT: roles.Fingerprint,
    roles.EMBEDDING: roles.Embedding,
}


# ---------------------------------------------------------------------------
print("\n\033[1m1. the conformance check is capable of failing\033[0m")

class _Incomplete:
    """An `Embedding` missing exactly one member (`status`). A protocol
    check that passes this is checking nothing."""
    id = "incomplete"
    device = "cpu"
    model = "all-MiniLM-L6-v2"

    def encode(self, texts):     # noqa: ANN001, ANN201
        raise NotImplementedError


check("a double missing one member is NOT the Protocol",
      isinstance(_Incomplete(), roles.Embedding), False)
_Incomplete.status = "ready"
check("and adding the member makes it one",
      isinstance(_Incomplete(), roles.Embedding), True)


# ---------------------------------------------------------------------------
print("\n\033[1m2. every landed backend satisfies roles.Implementation and "
      "builds its role\033[0m")

_built: dict[str, object] = {}

for _role, _protocol in LANDED.items():
    row = select.CANDIDATES[_role]
    # The candidate this machine would actually pick: the first in its row
    # that is available here. On linux-x64 the row leads with ct2_cuda,
    # which (rightly) says no on a box with no NVIDIA card -- a CI runner --
    # and demotes to ct2; asserting the *first* row entry is available only
    # held on a Mac.
    _cands = row.get(select.probe().target, row[select.ANY])

    def _usable(c) -> bool:
        m = __import__(f"vori.inference.backends.{c.module}", fromlist=["*"])
        return bool(m.available(select.probe()))

    if not _cands:
        # A role with a deliberately empty row on this target (addressing
        # outside Apple Silicon): the contract is that it is *reported
        # absent*, not that something builds. Later sections already guard
        # on `_role in _built`.
        _sel = select.choose(_role)
        check(f"{_role} has no candidate here, so choose() reports it absent",
              _sel.absent, True)
        continue

    cand = next((c for c in _cands if _usable(c)), _cands[0])
    module_path = f"vori.inference.backends.{cand.module}"
    module = __import__(module_path, fromlist=["*"])

    check(f"{cand.module} is filed under its own id",
          getattr(module, "id", None), cand.name)
    check(f"{cand.module} claims the {_role} role",
          getattr(module, "role", None), _role)
    check(f"{cand.module} satisfies roles.Implementation",
          isinstance(module, roles.Implementation), True)

    avail = module.available(select.probe())
    check(f"{cand.module}.available() answers an Availability",
          isinstance(avail, roles.Availability), True)
    check(f"{cand.module} is available on this machine ({avail.reason or 'yes'})",
          bool(avail), True)

    sel = select.choose(_role)
    check(f"select.choose({_role!r}) is not absent ({sel.reason or 'present'})",
          sel.absent, False)
    obj = sel.backend
    _built[_role] = obj
    check(f"the built {_role} object satisfies {_protocol.__name__}",
          isinstance(obj, _protocol), True)
    check(f"and carries the module's id", obj.id, cand.name)
    check(f"and says which device it ran on", bool(obj.device.strip()), True)


# ---------------------------------------------------------------------------
print("\n\033[1m3. no backend module imports its runtime at module scope"
      "\033[0m")

#: §1 question 1's list. A backend module may import any of these — that is
#: what a backend is for — but only inside `available()` or `build()`:
#: `capability.import_implementation` refuses a module that raises on
#: import, so a module-scope `import torch` turns a machine without torch
#: into a *broken build* instead of an honestly absent role.
RUNTIMES = {
    "mlx", "mlx_whisper", "mlx_lm", "torch", "onnxruntime", "ctranslate2",
    "faster_whisper", "kokoro", "misaki", "silero_vad", "resemblyzer",
    "sentence_transformers", "huggingface_hub", "transformers",
}


def _module_scope_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    found: set[str] = set()
    for node in tree.body:                      # top level only, by design
        if isinstance(node, ast.Import):
            found |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module.split(".")[0])
    return found


for _py in sorted(BACKENDS.glob("*.py")):
    if _py.name == "__init__.py":
        continue
    check(f"{_py.name} defers its runtime import",
          sorted(_module_scope_imports(_py) & RUNTIMES), [])


# ---------------------------------------------------------------------------
print("\n\033[1m4. what each backend had to carry across verbatim\033[0m")

if roles.STT in _built:
    import numpy as np

    from vori.config import CFG as _CFG_STT

    stt = _built[roles.STT]
    contract = stt.contract

    # §2.1's decode arguments are the conversation's behaviour, and T1.3's
    # instruction about them was explicit: keep every one, do not tidy them
    # on the way past. So read them back out of the call by AST rather than
    # trusting that they are still written down somewhere.
    source = ast.parse(
        (BACKENDS / "stt_mlx_whisper.py").read_text())
    calls = [n for n in ast.walk(source)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "transcribe"]
    check("there is exactly one transcribe call in the backend", len(calls), 1)
    kwargs = {k.arg: k.value for k in calls[0].keywords}
    check("it still passes all six decode kwargs over the audio",
          sorted(kwargs), ["condition_on_previous_text", "initial_prompt",
                           "language", "logprob_threshold",
                           "path_or_hf_repo", "temperature"])
    check("...over one positional argument, the audio",
          len(calls[0].args), 1)
    check("language is the literal 'en', and the contract agrees",
          (kwargs["language"].value, contract.language), ("en", "en"))
    check("condition_on_previous_text is literal False — the runaway "
          "repetition guard — and the contract agrees",
          (kwargs["condition_on_previous_text"].value,
           contract.condition_on_previous_text), (False, False))
    check("temperature is the tuple (0.0, 0.2) — greedy first, one "
          "repetition-triggered re-decode — and the contract agrees",
          (tuple(e.value for e in kwargs["temperature"].elts),
           (contract.temperature, contract.fallback_temperature)),
          ((0.0, 0.2), (0.0, 0.2)))
    check("logprob_threshold is literal None: only repetition falls back",
          kwargs["logprob_threshold"].value, None)
    check("initial_prompt is the caller's rendered prompt, not built here",
          isinstance(kwargs["initial_prompt"], ast.Name), True)

    check("greedy, because it is the only mode mlx-whisper has",
          contract.greedy, True)
    check("the prompt truncation rule is tail-keep (R§2.3 item 2)",
          contract.prompt_keep, "tail")
    check("and the measured prompt ceiling is config.py's 223",
          contract.prompt_max_tokens, 223)
    check("min_clip_s is the floor ears.py already refuses below "
          "(SAMPLE_RATE // 5)",
          contract.min_clip_s, (_CFG_STT.SAMPLE_RATE // 5) / _CFG_STT.SAMPLE_RATE)
    import platform as _platform
    if sys.platform == "darwin" and _platform.machine() == "arm64":
        # The guard below must not turn a Mac regression (ct2 built instead)
        # into a silent skip of the checks it protects.
        check("Apple Silicon builds the mlx backend, not ct2",
              stt.id, "mlx_whisper")
    if stt.id == "mlx_whisper":
        # Apple Silicon's backend. Elsewhere the built object is ct2 (its own
        # tier, model path and device are proved by test_stt_ct2.py), so
        # holding it to the mlx repo id and the Apple GPU is a Mac assumption.
        check("the tier is read off the repo id, because turbo and small do "
              "not produce the same transcripts", stt.tier, "turbo")
        check("and the model is the one CFG names", stt.model,
              _CFG_STT.WHISPER_MODEL)
        check("it runs on the Apple GPU", stt.device, "apple")

    # An empty transcript is a real answer, not a failure — `Ears` publishes
    # it as "nothing intelligible in this clip" and must not see an
    # exception instead.
    said = stt.transcribe(np.zeros(_CFG_STT.SAMPLE_RATE, dtype=np.float32),
                          None)
    check("a silent clip comes back as a stripped string, never a raise",
          isinstance(said, str) and said == said.strip(), True)

if roles.TTS in _built:
    import numpy as np

    from vori.config import CFG as _CFG_TTS
    from vori.mouth import Mouth

    tts = _built[roles.TTS]
    check("Kokoro is pinned to the CPU — FR-2's promise, and the report "
          "prints this field as the evidence for it", tts.device, "cpu")
    check("and the pipeline is actually told so, not left to decide",
          "device" in [k.arg for n in ast.walk(ast.parse(
              (BACKENDS / "tts_kokoro_torch.py").read_text()))
              if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "KPipeline"
              for k in n.keywords], True)
    check("it declares a word clock (FR-5)", tts.has_word_timing, True)

    chunks = list(tts.synthesise("One more sentence for the clock.",
                                 _CFG_TTS.KOKORO_VOICE, 1.0))
    check("synthesise yields at least one chunk", len(chunks) >= 1, True)
    first = chunks[0]
    check("the chunk states its rate rather than letting the sink assume",
          first.sample_rate, _CFG_TTS.TTS_SAMPLE_RATE)
    check("...and it is the one rate this design has",
          first.sample_rate, 24_000)
    check("the audio is float32 mono", (first.audio.dtype.name, first.audio.ndim),
          ("float32", 1))
    check("a declared word clock yields a list, never None — None means "
          "'this backend has no clock', which would be a lie here",
          isinstance(first.words, list), True)
    check("the timings are chunk-relative, so mouth.py's offset "
          "accumulation is not double-counting",
          first.words[0].start_s < 1.0, True)

    # The cue walk is the half that stayed above the seam, and it is the
    # half a listener would notice. Kokoro is not bit-reproducible run to
    # run (measured: two runs of unchanged code on `main` differ by the same
    # RMS as a run either side of this move), so the audio cannot be hashed
    # — but the CUES are deterministic, and they are what the highlight is.
    mouth = Mouth()
    mouth.load()
    audio, cues = mouth._synth("Hello the user, the auth router is registered.")
    check("the cue walk still produces a cue per anchored word",
          cues, [(0.225, 5), (0.4875, 9), (0.575, 14), (0.975, 15), (1.05, 19),
                 (1.2, 24), (1.4125, 31), (1.7, 34), (1.85, 45), (2.55, 46)])
    check("and the audio is the same length it was before the move",
          audio.shape, (66_600,))

    # FR-5's degrade, which mouth.py already implemented and must keep: a
    # backend with no clock at all lights the whole line rather than
    # crashing or standing still.
    class _Clockless:
        id = "clockless"
        device = "cpu"
        has_word_timing = False
        voices = ()

        def synthesise(self, text, voice, speed):
            yield roles.Synthesis(
                audio=np.zeros(2400, dtype=np.float32),
                sample_rate=_CFG_TTS.TTS_SAMPLE_RATE, words=None)

    clockless = Mouth()
    clockless._tts = _Clockless()
    got_audio, got_cues = clockless._synth("no clock here")
    check("a backend with no word clock gets the whole-line fallback, not "
          "a crash", (got_audio.shape, got_cues), ((2400,), []))

if roles.VAD in _built:
    import numpy as np
    import torch
    # silero-vad's own wheel imports torchaudio at module scope, and the lock
    # leaves torchaudio out on every target (pyproject.toml). The backend
    # installs a stand-in first; so does this test.
    from vori.inference.backends.vad_silero_torch import _stub_torchaudio_if_absent
    _stub_torchaudio_if_absent()
    try:
        from silero_vad import load_silero_vad
    except ImportError:
        if sys.platform == "darwin":
            raise       # the Mac has it; a missing import there is a failure
        load_silero_vad = None

    from vori.config import CFG as _CFG_VAD

    vad = _built[roles.VAD]
    check("Silero's required frame length is the backend's own constant, "
          "not a number read from a settings layer", vad.frame, 512)
    check("and the capture side cuts at the same number",
          _CFG_VAD.VAD_FRAME, vad.frame)

    # Same comparison the turn gate gets: load the model the old way,
    # beside it, and require the same float out of both. Three lines moved
    # (no_grad, from_numpy, the JIT call) and nothing may have shifted in
    # them.
    reference_vad = load_silero_vad() if load_silero_vad else None
    rng = np.random.default_rng(20260922)
    frames = [(rng.standard_normal(512) * 0.05).astype(np.float32),
              np.zeros(512, dtype=np.float32),
              (rng.standard_normal(512) * 0.4).astype(np.float32)]
    want = []
    if reference_vad is not None:
        with torch.no_grad():
            for f in frames:
                want.append(float(reference_vad(
                    torch.from_numpy(f.astype(np.float32)), 16_000).item()))
        check("the moved frames give bit-identical probabilities",
              [vad.probability(f) for f in frames], want)
    check("reset() exists and is safe to call", vad.reset(), None)
    # Selection is memoised, so two Ears share this object where each used
    # to load its own. reset() is what makes the second one start where the
    # first one did — and a model whose state did not actually clear would
    # answer the same frame differently the second time round.
    vad.reset()
    first = [vad.probability(f) for f in frames]
    vad.reset()
    check("and actually clears the recurrent state, so a fresh Ears hears "
          "what the first one heard", [vad.probability(f) for f in frames],
          first)

if roles.TURN in _built:
    import numpy as np

    from vori import turn_model
    from vori.config import CFG
    from vori.inference.backends import _ort

    gate = _built[roles.TURN]
    rng = np.random.default_rng(20260922)
    audio = (rng.standard_normal(8 * 16_000) * 0.05).astype(np.float32)

    # The paragraph that moved is the session half, and the only way to say
    # "it moved without changing" without a corpus is to build the session
    # the old way, beside it, and compare. Same weights, same SessionOptions,
    # same single feature block, and the two probabilities must be the same
    # float — not close, the same.
    tm = turn_model.TurnModel()
    tm._filters = turn_model._load_mel_filters()
    tm._window = np.hanning(turn_model._N_FFT + 1)[:-1].astype(np.float32)
    feats = tm._features(audio)[None]

    from huggingface_hub import hf_hub_download

    ort = _ort.runtime()
    so = ort.SessionOptions()
    so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    so.inter_op_num_threads = 1
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    reference = ort.InferenceSession(
        hf_hub_download(CFG.SMART_TURN_MODEL, CFG.SMART_TURN_FILE,
                        local_files_only=True),
        sess_options=so)
    want = float(reference.run(None, {"input_features": feats})[0][0].item())

    check("the moved session gives bit-identical probabilities",
          gate.p_finished(feats), want)
    check("the gate runs on the CPU, as turn_model.py always did",
          gate.device, "cpu")
    check("and reports ready once it has opened", gate.ready, True)

    # §2.4: one place, not three. A second ONNX backend must not have to
    # remember this — the check is that no other module can even say it.
    def _calls_telemetry_kill(path: Path) -> bool:
        for node in ast.walk(ast.parse(path.read_text())):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "disable_telemetry_events"):
                return True
        return False

    _callers = sorted(p.relative_to(REPO_ROOT).as_posix()
                      for p in (REPO_ROOT / "vori").rglob("*.py")
                      if _calls_telemetry_kill(p))
    check("`disable_telemetry_events()` is called in exactly one module",
          _callers, ["vori/inference/backends/_ort.py"])

    # And the gate above the seam still stands down rather than crashing
    # when the role is absent — the permissive verdict, identical to the
    # gate not existing (§2.4, FR-2).
    dead = turn_model.TurnModel()
    dead._backend = None
    check("an unloaded gate answers the permissive verdict",
          dead.predict(audio), (1.0, 0.0))

if roles.ADDRESSING in _built:
    from vori import addressing
    from vori.inference.backends import addressing_mlx_lm

    check("the classifier runs on the Apple GPU, which is why §4.2 leaves "
          "this role absent elsewhere", _built[roles.ADDRESSING].device, "apple")
    from vori.config import CFG as _CFG

    check("and reads its weights from CFG, because build() takes no arguments",
          _built[roles.ADDRESSING].model_name, _CFG.CLASSIFIER_MODEL)
    check("mlx_lm refuses off Apple silicon with a reason, not an ImportError",
          addressing_mlx_lm.available(
              roles.Hardware(os="windows", arch="x64", cpu_cores=8,
                             gpu=roles.GPU_NONE)).ok, False)

    # The two strings the backend is handed. They are the whole contract
    # between `addressing.py`'s policy and any classifier that ever fills
    # this role, and they used to be a `messages` list built three lines
    # from the `generate` call — so pin them here rather than trusting that
    # the split did not move a word.
    seen: dict = {}

    class _Spy:
        id = "spy"
        device = "cpu"

        def reply(self, system: str, user: str, max_tokens: int) -> str:
            seen.update(system=system, user=user, max_tokens=max_tokens)
            return '{"addressed": false, "kind": "chat"}'

    spy_classifier = addressing.Classifier()
    spy_classifier._backend = _Spy()
    verdict = spy_classifier.judge(["room: did you book the court"],
                                   "yeah I put us down for eight", name="vori")
    check("the system string is _INSTRUCTION with the wake word in it",
          seen.get("system"), addressing._INSTRUCTION.format(name="vori"))
    check("the user string is the window then the new utterance",
          seen.get("user"),
          "Recent transcript:\nroom: did you book the court\n\n"
          "NEW utterance: yeah I put us down for eight")
    check("an empty window renders as (none), not as an empty section",
          (addressing.Classifier.judge(spy_classifier, [], "hello",
                                       name="vori") is not None
           and "Recent transcript:\n(none)" in seen["user"]), True)
    check("max_tokens is the number the 250 ms budget was measured at",
          seen.get("max_tokens"), 48)
    check("and the reply is parsed above the seam, never by the backend",
          (verdict.addressed, verdict.kind), (False, "chat"))

if roles.FINGERPRINT in _built:
    import numpy as np

    from vori import owner
    from vori.config import CFG

    fp = _built[roles.FINGERPRINT]
    check("the fingerprint runs on the CPU, as owner.py always did",
          fp.device, "cpu")
    # The three abstentions §2.6 names, asked of the backend directly. Each
    # one is a real turn that would otherwise be thrown away on no signal.
    check("abstains on a clip below the 0.2 s floor",
          fp.embed(np.zeros(100, dtype=np.float32), CFG.SAMPLE_RATE), None)
    check("abstains on a sample rate this pipeline never produces",
          fp.embed(np.zeros(48_000, dtype=np.float32), 48_000), None)
    check("abstains on no audio at all",
          fp.embed(None, CFG.SAMPLE_RATE), None)

    vec = fp.embed(
        (np.random.default_rng(0).standard_normal(CFG.SAMPLE_RATE) * 0.05
         ).astype(np.float32), CFG.SAMPLE_RATE)
    check("and returns a 256-d vector otherwise", None if vec is None
          else vec.shape, (256,))
    check("L2-normalised, because owner.similarity takes the bare dot product",
          None if vec is None else round(float(np.linalg.norm(vec)), 5), 1.0)
    check("float32, the dtype OwnerPrint persists",
          None if vec is None else vec.dtype.name, "float32")
    # owner.embed is the door two test scripts monkeypatch by name, and the
    # session calls on three paths. It must still be that name.
    check("owner.embed still resolves to the same answer through the seam",
          owner.embed(np.zeros(100, dtype=np.float32), CFG.SAMPLE_RATE), None)

if roles.EMBEDDING in _built:
    from vori.inference.backends import embed_minilm_torch
    from vori.memory import embeddings

    check("the backend's model name and the store's cache key agree",
          embed_minilm_torch.MODEL, embeddings.DEFAULT_MODEL)
    check("the built encoder reports that model",
          _built[roles.EMBEDDING].model, embeddings.DEFAULT_MODEL)
    check("and starts in 'loading', not in a status it has not earned",
          _built[roles.EMBEDDING].status, "loading")
    check("`Encoder` in memory/embeddings.py IS roles.Embedding, renamed",
          embeddings.Encoder, roles.Embedding)


# ---------------------------------------------------------------------------
print("\n\033[1m5. stt_torch_whisper — the windows-arm64 STT candidate, "
      "never selected on this machine\033[0m")

# This Mac's own target is darwin-arm64, so §2's walk never reaches this
# module through select.choose() — it is imported and exercised directly,
# the same way §2 (ADDRESSING) already proves mlx_lm refuses off Apple
# silicon without going through the selector at all.
from vori.inference.backends import stt_torch_whisper as _tw

check("filed under its own id", _tw.id, "torch_whisper")
check("claims the stt role", _tw.role, roles.STT)
check("satisfies roles.Implementation", isinstance(_tw, roles.Implementation),
      True)

check("registered for windows-arm64 alone, behind whisper_dml and "
      "whisper_onnx — a row of its own, not a fallback bolted onto ANY's "
      "(whisper_dml first since W20)",
      select.CANDIDATES[roles.STT].get("windows-arm64"),
      (select.Candidate("whisper_dml", "stt_whisper_dml"),
       select.Candidate("whisper_onnx", "stt_whisper_onnx"),
       select.Candidate("torch_whisper", "stt_torch_whisper")))
check("windows-x64 is whisper_dml, then ct2 on the CPU (W20)",
      select.CANDIDATES[roles.STT].get("windows-x64"),
      (select.Candidate("whisper_dml", "stt_whisper_dml"),
       select.Candidate("ct2", "stt_ct2")))
check("ct2 is still the ANY pick — B2 must not touch it",
      [c.name for c in select.CANDIDATES[roles.STT][select.ANY]], ["ct2"])
check("mlx_whisper is still darwin-arm64's pick — B2 must not touch it",
      [c.name for c in select.CANDIDATES[roles.STT]["darwin-arm64"]],
      ["mlx_whisper"])

_arm_hw = roles.Hardware(os="windows", arch="arm64", cpu_cores=8,
                         gpu=roles.GPU_NONE)
_avail = _tw.available(_arm_hw)
check("available() answers an Availability", isinstance(_avail, roles.Availability),
      True)
if (importlib.util.find_spec("transformers") is not None
        and importlib.util.find_spec("torch") is not None):
    # Both are importable on this Mac (torch always is; transformers rides
    # in as a transitive dependency), so the only honest reason left to
    # refuse is the weights never having been fetched here.
    # Asked of what is actually on this machine's disk: a dev Mac may
    # well hold these weights (the built-in fallback row fetches them
    # wherever transformers is importable).
    _tw_dir = _tw._model_dir()
    if _tw_dir.is_dir() and any(_tw_dir.iterdir()):
        check("with transformers/torch importable and the weights on disk, "
              "it says yes", (_avail.ok, _avail.reason), (True, ""))
    else:
        check("with transformers/torch importable and no weights fetched on "
              "this machine, it refuses with the same sentence ct2 does for "
              "the same cause",
              (_avail.ok, _avail.reason), (False, roles.WEIGHTS_NOT_FETCHED))

_tw_built = _tw.build()
check("build() touches no runtime at all — lazy, same as ct2 and mlx",
      (_tw_built.id, _tw_built.device, _tw_built.tier),
      ("torch_whisper", "cpu", "small"))
check("and carries the shared decode contract — language 'en' as data even "
      "though the checkpoint enforces it structurally rather than through "
      "a kwarg (see the module docstring's first divergence)",
      (_tw_built.contract.language, _tw_built.contract.greedy,
       _tw_built.contract.temperature,
       _tw_built.contract.condition_on_previous_text),
      ("en", True, 0.0, False))
check("the model directory sits alongside ct2's, under stt/torch_whisper/small",
      Path(_tw_built.model).parts[-3:], ("stt", "torch_whisper", "small"))

# -- the decode call, AST-checked like both siblings' -----------------------
_tw_source = ast.parse((BACKENDS / "stt_torch_whisper.py").read_text())
_tw_calls = [n for n in ast.walk(_tw_source)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "generate"]
check("there is exactly one generate call in the backend", len(_tw_calls), 1)
_tw_kwargs = {k.arg: k.value for k in _tw_calls[0].keywords}
check("it passes five decode kwargs over the processed audio",
      sorted(_tw_kwargs), ["condition_on_prev_tokens", "do_sample",
                           "num_beams", "prompt_ids", "temperature"])
check("...over one positional argument, the audio features",
      len(_tw_calls[0].args), 1)
check("no language= kwarg at all — small.en is English-only and "
      "transformers refuses one; contract.language stays 'en' anyway, as "
      "data rather than as an argument",
      "language" in _tw_kwargs, False)
check("num_beams is the literal 1 and do_sample is the literal False — "
      "greedy, matching ct2's beam_size=1/best_of=1 and mlx's only mode",
      (_tw_kwargs["num_beams"].value, _tw_kwargs["do_sample"].value),
      (1, False))
check("condition_on_prev_tokens is literal False — transformers' own name "
      "for the runaway-repetition guard stt_ct2.py calls "
      "condition_on_previous_text",
      _tw_kwargs["condition_on_prev_tokens"].value, False)
check("temperature is literal 0.0, and the contract agrees",
      (_tw_kwargs["temperature"].value, _tw_built.contract.temperature),
      (0.0, 0.0))
check("prompt_ids is the caller's rendered prompt turned into ids, not "
      "built from a literal here",
      isinstance(_tw_kwargs["prompt_ids"], ast.Name), True)


# ---------------------------------------------------------------------------
print("\n\033[1m6. stt_ct2_cuda — Linux x64's GPU candidate makes stt_ct2's "
      "decode call, not one of its own (Linux plan L31)\033[0m")
from vori.inference.backends import stt_ct2 as _ct2  # noqa: E402
from vori.inference.backends import stt_ct2_cuda as _cuda  # noqa: E402

check("filed under its own id, claims stt, satisfies roles.Implementation",
      (_cuda.id, _cuda.role, isinstance(_cuda, roles.Implementation)),
      ("ct2_cuda", roles.STT, True))
_cuda_calls = [n for n in ast.walk(ast.parse(
    (BACKENDS / "stt_ct2_cuda.py").read_text()))
    if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
    and n.func.attr == "transcribe"]
check("its only transcribe call is super().transcribe(audio, prompt) — no "
      "decode kwargs of its own to drift",
      [ast.unparse(c) for c in _cuda_calls],
      ["super().transcribe(audio, prompt)"])
check("...and super() is Ct2STT, whose call §4 above holds to its literals",
      _cuda.Ct2CudaSTT.__mro__[1], _ct2.Ct2STT)
check("ct2 is still the ANY pick on every target without a row of its own",
      [c.name for c in select.CANDIDATES[roles.STT][select.ANY]], ["ct2"])


# ---------------------------------------------------------------------------
print("\n\033[1m7. VAD and smart-turn name the CPU on every target — Windows "
      "ships the DirectML runtime from W20 (build tasks §7)\033[0m")
for _mod in ("vad_silero_onnx", "turn_smartturn_onnx"):
    _sessions = [n for n in ast.walk(ast.parse((BACKENDS / f"{_mod}.py")
                                               .read_text()))
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                 and n.func.attr == "InferenceSession"]
    _named = [ast.literal_eval(k.value) for c in _sessions for k in c.keywords
              if k.arg == "providers"]
    check(f"{_mod}: every InferenceSession names providers=['CPUExecutionProvider']",
          (len(_sessions) > 0, _named), (True, [["CPUExecutionProvider"]]
                                         * len(_sessions)))


print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
