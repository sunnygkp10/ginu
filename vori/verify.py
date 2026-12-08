"""Artifact verification: is this thing real, and can we reach it?

An artifact is whatever string someone typed. Until this module existed
nothing ever checked one, so a product note could name a repo that was
renamed two months ago and read exactly like a note that was true. This
answers ONE question per artifact — is it real and can I reach it — and
answers it in a way that is worth trusting.

THREE OUTCOMES, not two. This distinction is the whole point:
- `verified`      it exists and we reached it.
- `unreachable`   we could NOT reach it: auth wall, DNS, timeout, a 500.
                  This is NOT a failure of the artifact. A private repo
                  the user cannot authenticate to from this machine is a
                  real repo; if it were marked the same as a typo the user
                  would learn to ignore the mark and the mark would be
                  worth nothing.
- `missing`       we reached the place it should be and it is not there.
                  This is the only outcome that means the note has rotted.

Plus `not-verifiable` — we have no honest check for this kind (or for
this identity), which reads as neutral and is never a complaint; and
`pending`, which is Work's, not ours (nothing has been checked yet).

Because unknown means unknown, every classifier here falls back to
`unreachable` rather than `missing`. Absence has to be positively
established by the far end saying so; a failure we cannot read is not
evidence that anything is gone.

WE NEVER CLONE OR CHECK ANYTHING OUT. For a repo we resolve the remote
(`git ls-remote`, hard timeout, no prompts) and separately report whether
a checkout already happens to exist on this machine. Cloning is something
The user asks for, never a side effect of adding a note.

The registry is the architecture: one verifier per kind, registered by
kind. Adding a kind later is writing a function and decorating it, never
editing a switch. A kind with no verifier registered is `not-verifiable`
by construction — dashboards, test suites and custom kinds are context
only in this codebase today, so they have no verifier and their neutral
answer costs nothing to keep honest.
"""

from __future__ import annotations

import os
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable

from .config import CFG
from . import winproc

#: what `state` can be, plus `pending` which only Work stores
STATES = ("pending", "verified", "unreachable", "missing", "not-verifiable")

_UA = f"vori-artifact-check/1 (+{CFG.API_BASE_URL})"


@dataclass(frozen=True)
class Result:
    state: str
    #: one short human clause, shown in the UI and quoted in the
    #: attention item — always what we actually observed, never a verdict
    reason: str
    #: repo only: an existing checkout on THIS machine, '' when there is
    #: none. Reported separately from the remote's own answer on purpose —
    #: "I have a copy" and "the remote is still there" are two facts and
    #: conflating them is how a deleted repo keeps looking fine.
    local: str = ""


# ── the way out to the world, in one injectable object ────────────────
#
# Everything that touches the network or the disk goes through a Probe,
# so the tests drive every verifier without a socket. The hard timeout
# lives here too: there is exactly one place to bound.

@dataclass
class Probe:
    timeout: float = float(CFG.VERIFY_TIMEOUT_S)

    def http(self, url: str) -> tuple[int, str]:
        """(status, transport error). status 0 means we never got one."""
        for method in ("HEAD", "GET"):
            req = urllib.request.Request(
                url, method=method, headers={"User-Agent": _UA, "Accept": "*/*"})
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    return int(getattr(r, "status", 200) or 200), ""
            except urllib.error.HTTPError as e:
                # a server that dislikes HEAD is not an answer about the
                # doc — ask again properly before believing it
                if method == "HEAD" and e.code in (400, 403, 405, 501):
                    continue
                return int(e.code), ""
            except urllib.error.URLError as e:
                return 0, _short(getattr(e, "reason", e))
            except TimeoutError:
                return 0, f"timed out after {self.timeout:.0f}s"
            except Exception as e:                      # noqa: BLE001
                return 0, _short(e)
        return 0, "no answer"

    def git(self, url: str) -> tuple[int, str]:
        """(returncode, stderr) from `git ls-remote` — resolve only. No
        clone, no checkout, no working tree; nothing lands on disk."""
        env = dict(os.environ)
        # never block on a credential prompt: an artifact check that
        # hangs waiting for a password is a check that blocks a session
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_ASKPASS"] = "true"
        env["SSH_ASKPASS"] = "true"
        env.setdefault("GIT_SSH_COMMAND", "ssh -oBatchMode=yes")
        try:
            p = subprocess.run(["git", "ls-remote", "--heads", url],
                               capture_output=True, text=True, env=env,
                               timeout=self.timeout,
                               creationflags=winproc.creationflags())
        except subprocess.TimeoutExpired:
            return 124, f"timed out after {self.timeout:.0f}s"
        except OSError as e:
            return 127, _short(e)
        return p.returncode, (p.stderr or "").strip()

    def isdir(self, path: str) -> bool:
        return bool(path) and os.path.isdir(os.path.expanduser(path))

    def isfile(self, path: str) -> bool:
        return bool(path) and os.path.isfile(os.path.expanduser(path))


def _short(e: object, cap: int = 90) -> str:
    s = re.sub(r"\s+", " ", str(e)).strip()
    return s[:cap]


# ── the registry: one verifier per kind ───────────────────────────────

Verifier = Callable[[dict, Probe], Result]
_VERIFIERS: dict[str, Verifier] = {}


def verifier(kind: str) -> Callable[[Verifier], Verifier]:
    """Register the check for one kind. The whole extension story: a new
    kind is a new function with this decorator on it."""
    def deco(fn: Verifier) -> Verifier:
        _VERIFIERS[kind] = fn
        return fn
    return deco


def kinds() -> tuple[str, ...]:
    """Which kinds have a real check today — the rest answer neutrally."""
    return tuple(sorted(_VERIFIERS))


def verify(artifact: dict, probe: Probe | None = None) -> Result:
    """Check one artifact. Takes the whole artifact dict rather than a
    identity string so a later verifier can use fields this one never
    heard of without changing every caller.
    Never raises: a verifier that blows up is `unreachable` — a bug on
    our side is emphatically not evidence that the user's repo is gone.
    """
    fn = _VERIFIERS.get(str(artifact.get("kind") or ""))
    if fn is None:
        return Result("not-verifiable",
                      "context only — Ginu has no check for this kind")
    try:
        return fn(artifact, probe or Probe())
    except Exception as e:                              # noqa: BLE001
        return Result("unreachable", f"the check itself failed: {_short(e)}")


# ── shared classifiers ────────────────────────────────────────────────

#: the far end refused us, or never let us ask — about US, not about it
_AUTH = (
    "authentication failed", "could not read username", "could not read password",
    "permission denied", "access denied", "403 forbidden", "terminal prompts disabled",
    "host key verification failed", "publickey", "invalid credentials",
    "authorization", "unauthorized",
)
#: we never got there at all
_NETWORK = (
    "could not resolve", "name or service not known", "unable to access",
    "connection refused", "connection reset", "connection timed out",
    "timed out", "network is unreachable", "operation timed out",
    "ssl", "certificate", "temporary failure in name resolution", "no route to host",
)
#: the far end answered, and its answer was "there is nothing here"
_ABSENT = (
    "repository not found", "not found", "does not exist", "no such repository",
    "remote: repository", "404",
)

#: The same three lists, public, for the other classifiers in this codebase
#: facing the same three-way question — `vori/extensions/integration_probe.py`
#: reads `NETWORK_WORDS` so that a DNS failure inside an integration's probe
#: lands on the same side of the line as one here. One list, so the two
#: cannot drift.
AUTH_WORDS, NETWORK_WORDS, ABSENT_WORDS = _AUTH, _NETWORK, _ABSENT


def _classify_git(rc: int, err: str) -> Result:
    """Order matters, and it is the order of certainty. Auth first: a
    forge that hides a private repo behind "not found" still says
    "could not read Username" when we never authenticated, so checking
    auth before absence keeps the private-repo case out of `missing`.
    Absence is only believed when nothing about the failure was about
    us. Anything unrecognised is `unreachable` — we do not guess a
    repo away on a message we cannot read.

    The residual ambiguity, stated plainly: a forge answers "repository
    not found" both for a repo that never existed and for a private one
    our key can see nothing of. Once authentication itself succeeded we
    take the host at its word and say `missing`, and the reason string
    quotes the host so the ambiguity is visible rather than hidden.
    """
    if rc == 0:
        return Result("verified", "the remote resolved")
    low = err.lower()
    if any(s in low for s in _AUTH):
        return Result("unreachable", f"authentication was refused here: {_short(err)}")
    if any(s in low for s in _NETWORK):
        return Result("unreachable", f"could not reach the host: {_short(err)}")
    if any(s in low for s in _ABSENT):
        return Result("missing", f"the host answered: {_short(err)}")
    return Result("unreachable", _short(err) or f"git ls-remote exited {rc}")


def _classify_http(status: int, err: str) -> Result:
    """2xx/3xx it is there; 401/403/407/429 is a wall in front of us, not
    an absence; 404/410 is the server saying there is nothing here; every
    other code is the server having a bad day, which tells us nothing
    about the artifact."""
    if status == 0:
        return Result("unreachable", f"could not reach it: {err or 'no answer'}")
    if 200 <= status < 400:
        return Result("verified", f"fetched it (HTTP {status})")
    if status in (401, 403, 407, 429):
        return Result("unreachable", f"we are not allowed to fetch it (HTTP {status})")
    if status in (404, 410):
        return Result("missing", f"the server says it is not there (HTTP {status})")
    return Result("unreachable", f"the server answered HTTP {status}")


_URL_RE = re.compile(r"^https?://", re.I)
_SCP_RE = re.compile(r"^[\w.-]+@[\w.-]+:")
_GIT_URL_RE = re.compile(r"^(?:https?|ssh|git)://", re.I)


def _http_target(a: dict) -> str:
    """The address to fetch: an identity that is already a URL, else the
    explicit link. Nothing is invented — a name is not an address."""
    identity = str(a.get("identity") or "").strip()
    if _URL_RE.match(identity):
        return identity
    url = str(a.get("url") or "").strip()
    return url if _URL_RE.match(url) else ""


# ── repo ──────────────────────────────────────────────────────────────

@verifier("repo")
def _verify_repo(a: dict, probe: Probe) -> Result:
    """Resolve the remote; report a local checkout separately. Never
    clone (this is the explicit rule, not an implementation detail)."""
    identity = str(a.get("identity") or "").strip()
    remote = identity if (_GIT_URL_RE.match(identity) or _SCP_RE.match(identity)) else ""
    if not remote:
        url = str(a.get("url") or "").strip()
        remote = url if _URL_RE.match(url) else ""
    local = ""
    path = str(a.get("path") or "")
    if probe.isdir(path):
        # `.git` is a directory in a clone and a FILE in a linked worktree —
        # both are a checkout that already exists here
        dot = os.path.join(os.path.expanduser(path), ".git")
        if probe.isdir(dot) or probe.isfile(dot):
            local = os.path.expanduser(path)
    if not remote:
        # a repo named rather than addressed: there is nothing to resolve,
        # and guessing a host would be the exact dishonesty this module
        # exists to remove
        return Result("not-verifiable",
                      "named, not addressed — no remote URL to resolve", local)
    rc, err = probe.git(remote)
    r = _classify_git(rc, err)
    return Result(r.state, r.reason, local)


# ── doc ───────────────────────────────────────────────────────────────

@verifier("doc")
def _verify_doc(a: dict, probe: Probe) -> Result:
    """Fetched, or read. A URL is the durable address so it wins; a doc
    that is only ever a file on this machine is checked on disk."""
    url = _http_target(a)
    if url:
        return _classify_http(*probe.http(url))
    path = str(a.get("path") or "")
    if path:
        if probe.isfile(path) or probe.isdir(path):
            return Result("verified", f"read from disk at {os.path.expanduser(path)}")
        return Result("missing", f"nothing at {os.path.expanduser(path)} on this machine")
    return Result("not-verifiable",
                  "no URL and no local file — a name alone can't be fetched")


# ── pipeline ──────────────────────────────────────────────────────────

@verifier("pipeline")
def _verify_pipeline(a: dict, probe: Probe) -> Result:
    """Its status has to be readable somewhere. A pipeline NAME does not
    say which CI system owns it, and there is no registry of CI systems to
    consult, so a bare name is not-verifiable rather than a guess."""
    url = _http_target(a)
    if not url:
        return Result("not-verifiable",
                      "no status URL — a pipeline name doesn't say which system to ask")
    return _classify_http(*probe.http(url))


# ── package ───────────────────────────────────────────────────────────

#: the registries whose "does this name exist" endpoint we know. Keyed by
#: the prefix the identity has to carry, because a bare package name does
#: NOT determine a registry: `requests` is a PyPI package and an npm
#: package and neither answer would be honest.
REGISTRIES: dict[str, str] = {
    "pypi": "https://pypi.org/pypi/{name}/json",
    "npm": "https://registry.npmjs.org/{name}",
    "crates": "https://crates.io/api/v1/crates/{name}",
    "rubygems": "https://rubygems.org/api/v1/gems/{name}.json",
}


def _package_target(identity: str) -> tuple[str, str]:
    """(registry, name), or ('', '') when the name does not determine one.

    Two shapes are unambiguous: an explicit `pypi:requests` prefix, and
    npm's own `@scope/name` syntax, which no other registry uses. A bare
    name is deliberately left undecided.
    """
    ident = identity.strip()
    if ident.startswith("@") and "/" in ident:
        return "npm", ident
    prefix, sep, rest = ident.partition(":")
    if sep and prefix.lower() in REGISTRIES and rest.strip():
        return prefix.lower(), rest.strip()
    return "", ""


@verifier("package")
def _verify_package(a: dict, probe: Probe) -> Result:
    identity = str(a.get("identity") or "")
    registry, name = _package_target(identity)
    if not registry:
        return Result(
            "not-verifiable",
            "which registry? name it pypi:… or npm:… and Ginu will check")
    status, err = probe.http(REGISTRIES[registry].format(
        name=urllib.parse.quote(name, safe="@/")))
    r = _classify_http(status, err)
    if r.state == "verified":
        return Result("verified", f"{registry} has it")
    if r.state == "missing":
        return Result("missing", f"{registry} has no package called {name}")
    return r
