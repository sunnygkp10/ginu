"""Is this utterance for us — the small local LM, mlx-lm on Apple silicon.

T1.3, design §1.1's inventory row `Classifier._load`, `judge`
(`addressing.py:173-223`) and §2.5. Three calls moved: `mlx_lm.load`,
`tokenizer.apply_chat_template` and `mlx_lm.generate`. Nothing else did.

**This backend does not know what a verdict is.** It turns two strings into
a third. `_INSTRUCTION`, `_parse`, `RollingWindow`, `log_verdict` and the
abstain-accepts policy all stay in `addressing.py`, so the classification
*policy* is one implementation on every platform and only the generation is
swapped. Applying the chat template is the exception, and belongs here for
a concrete reason: the template is the tokenizer's, and the tokenizer is
this module's.

The weights are Qwen3-0.6B at 4-bit (`CFG.CLASSIFIER_MODEL`), read from the
Hugging Face cache. The model name is read here rather than passed in
because `build()` takes no arguments by contract (`roles.Implementation`):
a backend reads what it needs from `CFG`, the same way `Classifier` used to.

Apple silicon only, and honestly so. §4.2 and §13 leave this role **absent
in the first release** off the Mac: the research's only non-Apple data point
is an order of magnitude over budget and this sits on the input path of
every utterance. `select.CANDIDATES[addressing]` therefore has an explicitly
empty row for every other target, and `addressing_llama_cpp.py` is the named
second implementation for a later release, gated on a measured verdict under
budget on the reference CPU.

A call that cannot be answered **raises**. That is not absence — absence is
decided once, at selection — it is a present backend failing, and
`addressing.py`'s existing `except Exception: return None` turns it into the
abstention the caller already accepts.
Budget: `roles.BUDGETS["addressing"]` — 250 ms per verdict (measured p90
0.24 s, row 2).
"""
from __future__ import annotations

import importlib.util
import threading

from ...config import CFG
from .. import roles

id = "mlx_lm"
role = roles.ADDRESSING


def available(hardware: roles.Hardware) -> roles.Availability:
    """Apple silicon, with mlx-lm installed.

    The hardware check is not belt-and-braces over the candidate table: an
    override (`VORI_BACKENDS=addressing=mlx_lm`) reaches this module on any
    target, and §2.8's refusal rule needs a *reason* to print rather than an
    ImportError from the middle of mlx. `find_spec` answers the second half
    without importing mlx, which on this machine costs a second.
    """
    if hardware.gpu != roles.GPU_APPLE:
        return roles.Availability.no(
            f"mlx runs on Apple silicon only, and this is {hardware.target}",
            hint="addressing has no portable local classifier in this "
                 "release; a session without it treats every utterance as "
                 "addressed, which is the abstain-accepts path")
    if importlib.util.find_spec("mlx_lm") is None:
        return roles.Availability.no(
            "mlx-lm is not installed",
            hint="it is a declared dependency on Apple silicon; a runtime "
                 "missing it is a broken install")
    return roles.Availability.yes()


def build() -> "MlxLmAddressing":
    return MlxLmAddressing()


class MlxLmAddressing:
    """The Qwen call, loaded lazily and kept resident (input-gating spec §9).

    Lazy because `select.choose()` runs before the models load (§2.8 item
    4); resident because a 0.6B model reloaded per utterance is the latency
    trap the spec named. The first `reply()` pays the load — `Classifier.warm()`
    is what makes that happen at start-up, alongside the other model loads,
    rather than on the first real utterance.
    """

    id = "mlx_lm"
    device = "apple"

    def __init__(self, model_name: str | None = None) -> None:
        self.model_name = model_name or CFG.CLASSIFIER_MODEL
        self._model = None
        self._tokenizer = None
        self._lock = threading.Lock()

    def _load(self):
        if self._model is not None:
            return self._model
        with self._lock:
            if self._model is None:
                from mlx_lm import load

                self._model, self._tokenizer = load(self.model_name)
        return self._model

    def reply(self, system: str, user: str, max_tokens: int) -> str:
        """One generation. Raises on anything that stops it — the caller
        owns what a failure means."""
        model = self._load()

        from mlx_lm import generate

        prompt = self._tokenizer.apply_chat_template(
            [{"role": "system", "content": system},
             {"role": "user", "content": user}],
            add_generation_prompt=True,
            # Qwen3's template flag: classification wants its tens-of-ms
            # path, not a thinking budget.
            enable_thinking=False,
        )
        return generate(model, self._tokenizer, prompt=prompt,
                        max_tokens=max_tokens, verbose=False)
