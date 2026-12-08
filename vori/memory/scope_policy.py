"""Who may enter `about-me` — the one scope that is about the person.
`about-me` is the only memory scope whose subject is the user rather than the
work (`notes.PERSONAL_SCOPE`), and it is the only one with a reader that
speaks in their voice: `personal.catch_up` calls every active note in it a
*thread* and renders the lot under "what has been going on with the user". A
note that lands here wrongly is not merely filed in the wrong folder — it
is asserted back to the user as something about their life.
For example "AEC on this machine measures as poor" — a reading from
`test_aec.py` — filed as a fact about the person and presented at the top of
every session.
The cause was not a classifier ignoring a rule; it was that no rule
existed. `model.py`'s `_SCOPE_HINT` listed `about-me` as a legal string and
defined only `conventions` and `decisions`, so the model's sole cue was the
English of the words "about me" — and a pass reading "this machine", on the user's
machine, has nothing telling it the two are different.
The rule: better no memory than a wrong one in the wrong section.
Abstaining is the correct outcome, so this module's job is to make
abstaining happen — not to sort candidates, but to refuse the ones it
cannot vouch for.

Two tests, and the second outranks the first:

1. **Subject** — does the text name a person at all?
2. **Environment veto** — does it name a machine, a file, a test, a branch,
   a build, a command? If so it is refused *regardless of the subject
   test*, because "The user's machine has poor AEC" names the user and is still a
   fact about a machine. Overlap is exactly the failure case, so overlap
   has to resolve as refusal.

A refusal is a drop, not a re-file. Moving the candidate to `conventions`
would be guessing in the other direction — the same failure wearing a
different hat — and the whole point is that a guess is not good enough to
write. The caller logs the refusal so the abstention is observable rather
than silent.

This gates the DREAMER only. Two writers are deliberately outside it: the
user saying "remember that I..." through `memory.remember` or the memory
tab, which is not a guess and needs no gate; and `vault_docs`' profile.md
path, which is about the person by construction.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

#: A person is named. Deliberately narrow: `they`/`them` are excluded
#: because they refer to tests, agents and tasks at least as often as to
#: anyone, and a subject test that fires on "the fixtures... they" would
#: admit the very thing this module exists to keep out. First person is
#: excluded for the same reason — the dreamer writes in the third person,
#: so an "I" in a candidate is quoted material, not the subject.
_PERSON = re.compile(
    r"(?<![\w-])(?:you|your|yours|yourself|he|him|his|himself|"
    r"the user|the owner|the user's|his own)(?![\w-])",
    re.IGNORECASE)

#: A filename, optionally with a line cite — `session.py:102`,
#: `tauri.conf.json:4`.
_FILE = re.compile(
    r"(?<![\w-])[\w./-]+\.(?:py|pyi|ts|tsx|js|jsx|mjs|cjs|md|json|jsonl|"
    r"ya?ml|toml|lock|sh|zsh|rs|swift|kt|java|go|c|h|cpp|css|scss|html|"
    r"conf|cfg|ini|env|plist|sql|txt|log)(?::\d+)?(?![\w-])",
    re.IGNORECASE)

#: A shell-ish or code-ish token: `--flag`, `ENV_VAR=1`, `SCREAMING_CASE`,
#: `thing()`, a backticked span.
_CODEISH = re.compile(
    r"(?:--[a-z][\w-]{2,})"          # --long-flag
    r"|(?:\b[A-Z][A-Z0-9]{2,}(?:_[A-Z0-9]+)+\b)"   # SCREAMING_SNAKE_CASE
    r"|(?:\b\w+\(\))"                # a call
    r"|`[^`]+`")                     # inline code

#: Nouns whose presence means the sentence is about the work, the tooling
#: or the box it runs on, whoever it mentions. Matched whole-word, plural
#: tolerated by the `s?` suffix in the pattern built below.
_ENV_NOUNS = (
    # the box and what runs on it
    "machine", "laptop", "macbook", "hardware", "device", "cpu", "gpu",
    "ram", "disk", "microphone", "mic", "speaker", "earphone", "headphone",
    "port", "localhost", "daemon", "process", "binary", "bundle", "socket",
    "driver", "kernel", "os", "platform", "runtime", "container",
    # code and the repo
    "codebase", "repo", "repository", "branch", "commit", "merge", "diff",
    "pr", "refactor", "module", "function", "class", "variable", "config",
    "flag", "schema", "api", "endpoint", "database", "cache", "queue",
    "handler", "parser", "regex", "import", "dependency", "package",
    "bug", "regression", "exception", "traceback", "stacktrace", "patch",
    # building, testing, shipping
    "test", "suite", "fixture", "assertion", "coverage", "lint", "linter",
    "ci", "build", "rebuild", "compiler", "deploy", "deployment",
    "pipeline", "release", "artifact", "server", "relay", "stack",
    "log", "metric", "dashboard", "baseline", "benchmark", "corpus",
)
_ENV = re.compile(
    r"(?<![\w-])(?:" + "|".join(re.escape(n) for n in _ENV_NOUNS) +
    r")e?s?(?![\w-])", re.IGNORECASE)


@dataclass(frozen=True)
class Decision:
    """`admit` plus why, and the span that decided it.

    `reason` is one of `"ok"`, `"environment"`, `"no-person"`, `"empty"`.
    `evidence` is the literal text that triggered a refusal — the caller
    logs it, so a refusal can be argued with instead of merely counted.
    """
    admit: bool
    reason: str
    evidence: str = ""

    def __bool__(self) -> bool:            # `if admits_personal(...)`
        return self.admit


def admits_personal(title: str, body: str = "") -> Decision:
    """May this candidate be written to `about-me`?

    Refuses by default. Returns `Decision(False, ...)` for anything whose
    subject is not unambiguously a person, and for anything naming the
    environment even when it *also* names a person.
    """
    text = f"{title}\n{body}".strip()
    if not text:
        return Decision(False, "empty")

    for pattern in (_FILE, _CODEISH, _ENV):
        m = pattern.search(text)
        if m:
            return Decision(False, "environment", m.group(0))

    m = _PERSON.search(text)
    if not m:
        return Decision(False, "no-person")
    return Decision(True, "ok", m.group(0))
