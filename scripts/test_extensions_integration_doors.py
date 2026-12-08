#!/usr/bin/env python3
"""B3, the last of it — Integrations gets a create/edit/delete door, driven
through the real one.

The e2e report's B3 was fixed for Skills and Agents on `task/extdoors` and
left open for Integrations: `integrations.create_integration` had exactly
one caller in the whole tree (`adapters/claude_mcp.py`, adopting Claude
Code's own user-scope MCP servers) and `update_integration` /
`delete_integration` had none at all. So an integration could come into
being only by vori noticing one that already existed somewhere else, and
could never be changed or removed by anybody.

This file is the proof that all five verbs are now reachable, and it is
built the way B1's lesson demands and `test_extensions_skill_agent_doors.py`
already follows:

**Nothing below calls `on_ext` as a bare function for a happy path.** Every
write goes `argv → vori.taskctl.main() → a real JSON line → a real unix
socket → VerbServer → Session._ext_verb → on_ext → the vault`. That is the
chain the model uses, and B1 was a case of that chain missing its middle
while the unit tests stayed green — `on_ext` answering perfectly while the
command line the model is told to type had no branch for it. Both halves
are checked here: the socket answers, AND `taskctl` parses.

The screen's door is checked the same way, at its own entry point:
`Session`'s `integration_verb` act, which is a pass-through to the SAME
`on_ext`. There is no second rulebook, and the test is what says so.

## The rule this file exists for

**A credential value is never accepted by a verb** (IN-12). Case 5.1 of the
e2e pass proved it for `ext integration secret set`; the risk a create form
introduces is the same value arriving one level out, on the definition. So
every spelling that case fires — `value`, `secret`, `token`, `credential`,
`password`, `arg` — is fired here at `create` and at `edit`, in three
places each: on the request, on `fields`/`patch`, and on a credential
declaration inside them. None may be accepted, echoed, or reach a file.

Then the backstops behind that refusal, because a guard nobody has watched
fail is a guard nobody knows the shape of: a token-shaped literal in
`mcp.env` (a legal place for a NON-credential value) and one in a
`probe.run` command line (which no field-level validation looks at, and
which `VaultWriter`'s content lint catches instead).

The keychain is never the real one: a scratch in-memory backend is
installed before anything runs. State lives in a scratch `VORI_HOME`, and
`VORI_CLAUDE_SKILLS` is redirected there too — booting a session boots the
skill sync adapter, and that adapter prunes directories under its root.

Run:  .venv/bin/python scripts/test_extensions_integration_doors.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import sys
import tempfile
import zlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FAILED = 0

#: Token-shaped on purpose, so the vault's own content lint would refuse it
#: if a field-level check ever let it past.
TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0" + "kLmNoP"

#: Not token-shaped, so nothing but the verb layer's own guard can stop it.
#: If this string reaches a file, the guard is what failed.
PLAIN = "hunter2-not-token-shaped"

#: Exactly what e2e case 5.1 fires at the secret verb.
SPELLINGS = ("value", "secret", "token", "credential", "password", "arg")


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def install_scratch_keychain():
    """Replace the process's keyring backend with an in-memory one, before
    the first call, so the real macOS keychain is never opened."""
    import keyring
    from keyring.backend import KeyringBackend
    from keyring.errors import PasswordDeleteError

    class Scratch(KeyringBackend):
        priority = 1  # type: ignore[assignment]

        def __init__(self) -> None:
            self.store: dict[tuple[str, str], str] = {}

        def get_password(self, service, username):
            return self.store.get((service, username))

        def set_password(self, service, username, password):
            self.store[(service, username)] = password

        def delete_password(self, service, username):
            if (service, username) not in self.store:
                raise PasswordDeleteError(username)
            del self.store[(service, username)]

    backend = Scratch()
    keyring.set_keyring(backend)
    return backend


def main() -> int:
    import numpy as np

    keychain = install_scratch_keychain()

    # `ignore_cleanup_errors`: booting a real session starts threads that
    # may still be touching the scratch home when the block exits, and a
    # tidy-up race must not read as a test failure.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ["VORI_HOME"] = tmp
        # NEVER the real ~/.claude/skills: booting a session boots the sync
        # adapter, and its prune is a real delete.
        os.environ["VORI_CLAUDE_SKILLS"] = os.path.join(tmp, "claude", "skills")

        from vori import ipc, taskctl
        from vori import workers as workers_mod
        from vori.config import CFG
        from vori.extensions import index as ext_index
        from vori.extensions import integrations
        from vori.extensions import verbs as ext_verbs
        from vori.memory.system import MemorySystem
        from vori.session import VoiceSession as Session
        from vori.state import memmeta, runtime
        from vori.state.relay import Relay
        from vori.state.server import StateServer

        class Bag:
            status = "ready"

            def encode(self, texts):
                out = np.zeros((len(texts), 64))
                for i, t in enumerate(texts):
                    for tok in t.lower().split():
                        out[i, zlib.crc32(tok.encode()) % 64] += 1.0
                return out / (np.linalg.norm(out, axis=1, keepdims=True) + 1e-12)

        real_boot = MemorySystem.boot.__func__

        def boot(cls, **kw):
            kw.setdefault("encoder", Bag())
            kw.setdefault("model_name", "test-bag")
            kw.setdefault("skip_lock", True)
            kw.setdefault("seed", False)
            return real_boot(cls, **kw)
        MemorySystem.boot = classmethod(boot)

        CFG.VAULT = True
        CFG.VERIFY = False
        CFG.WORKDIR = tmp
        CFG.STATE_STORE = True
        CFG.STATE_DIR = os.path.join(tmp, "state")
        CFG.TRIGGERS = False
        memmeta.NOTES_DIR = os.path.join(tmp, "notes")
        memmeta.PRIMERS_DIR = os.path.join(tmp, "primers")
        runtime.reset()
        rt = runtime.get()
        w_sess = rt.claim("session")
        memmeta.reindex()
        relay = Relay(rt)
        with open(os.path.join(tmp, "index.html"), "w") as f:
            f.write("<title>vori</title>")
        srv = StateServer(rt, relay, port=0, web_root=tmp)

        sess = Session.__new__(Session)
        sess._pool = None
        sess._verb_server = None
        sess._review = None
        sess._state_server = srv
        sess._state_session = w_sess
        sess._resume_project = ""
        # _state_register_acts builds a session-scoped FeedbackActs from this;
        # a stub that skips __init__ has to supply it or registration raises.
        sess._session_id = "test"
        events: list[str] = []
        from vori import ui as _ui
        _orig_event = _ui.event
        _ui.event = lambda kind, text, *a, **k: events.append(text)
        try:
            Session._work_start(sess, rt)
        finally:
            _ui.event = _orig_event

        check("the vault booted", sess._extensions is not None
              and not sess._extensions.failed, " | ".join(events))
        vault_dir = pathlib.Path(sess._memory.vault.path)

        scratch_sock = os.path.join(tmp, "run", "session.sock")
        orig_sock, workers_mod.SOCKET_PATH = workers_mod.SOCKET_PATH, scratch_sock
        vs = workers_mod.VerbServer(None)
        # taskctl runs in this process, so it plays the session's engine;
        # anything else on the socket is a lane, and lanes may not write
        # extensions (plan §5.3 G1/G2, scripts/test_ext_caller_identity.py).
        vs.session_pids = lambda: {os.getpid()}
        sess._verb_server = vs
        Session._wire_vault_verbs(sess)
        vs.start()

        # The screen's acts. A live session registers these from
        # `_start_workers`; `_work_start` alone does not, so the browser
        # half has to be wired here on purpose or this file would be
        # checking one door and claiming two.
        Session._state_register_acts(sess, srv)

        def raw(payload: dict) -> dict:
            s = ipc.connect(scratch_sock, timeout=10)
            s.sendall(json.dumps(payload).encode() + b"\n")
            line = s.makefile("r").readline()
            s.close()
            return json.loads(line or "{}")

        _orig_request = taskctl.request

        def ctl(*argv: str) -> dict:
            """`python -m vori.taskctl <argv>` — argv parsing included, so a
            door this file proves is a door the model can actually type."""
            taskctl.request = lambda payload: _orig_request(payload, path=scratch_sock)
            out = io.StringIO()
            try:
                with contextlib.redirect_stdout(out):
                    taskctl.main(list(argv))
            finally:
                taskctl.request = _orig_request
            return json.loads(out.getvalue().strip().splitlines()[-1])

        def on_disk(slug: str) -> str:
            p = vault_dir / "extensions" / "integrations" / f"{slug}.yaml"
            return p.read_text() if p.is_file() else ""

        def every_file() -> str:
            """Every byte under extensions/, for asking the one question
            that matters after a refusal: is it anywhere at all?"""
            base = vault_dir / "extensions"
            return "".join(p.read_text(errors="replace")
                           for p in sorted(base.rglob("*")) if p.is_file())

        try:
            print("\ncreate — the verb that had one caller, and it wasn't a person")
            r = ctl("ext", "integration", "create", json.dumps({
                "name": "Dev account",
                "use_when": "the cloud account the staging pipeline runs under",
                "integration_kind": "command",
                "probe": {"run": "cloudtool whoami", "timeout_s": 20},
                "repair": {"run": "cloudtool login --profile dev",
                           "interactive": True, "unattended": True},
                "secrets": [{"key": "token", "env_var": "CLOUD_TOKEN",
                             "required": True,
                             "hint": "from the account settings page"}],
                "notes": "Ask ops for a dev profile first.",
            }))
            check("`ext integration create` answers ok", r.get("ok") is True,
                  json.dumps(r)[:300])
            slug = ((r.get("item") or {}).get("slug")) or ""
            check("…with the slug derived from the name", slug == "dev-account",
                  json.dumps(r)[:200])
            check("…and the definition is on disk in the vault",
                  "cloudtool whoami" in on_disk(slug), on_disk(slug)[:200])
            check("…declaring the credential SLOT, and no value",
                  "CLOUD_TOKEN" in on_disk(slug) and "value" not in on_disk(slug),
                  on_disk(slug)[:300])
            check("…with interactive forcing unattended false, in the file",
                  "unattended: false" in on_disk(slug).replace("unattended: False",
                                                               "unattended: false"),
                  on_disk(slug)[:400])
            listed = ctl("ext", "list", "--kind", "integration")
            check("…and `ext list --kind integration` finds it",
                  any(i.get("slug") == slug for i in (listed.get("items") or [])),
                  json.dumps(listed)[:300])

            print("create refuses what it should")
            r = ctl("ext", "integration", "create", '{"name": "No kind"}')
            check("no integration_kind is refused", r.get("ok") is False,
                  json.dumps(r)[:200])
            check("…naming the field", "integration_kind" in str(r.get("error")),
                  json.dumps(r)[:200])
            r = ctl("ext", "integration", "create",
                    '{"name": "Both", "integration_kind": "mcp", '
                    '"mcp": {"command": "x"}, "probe": {"run": "y"}}')
            check("an mcp definition carrying a hand-written probe is refused",
                  r.get("ok") is False and "probe" in str(r.get("error")),
                  json.dumps(r)[:250])
            r = ctl("ext", "integration", "create", "{not json")
            check("bad JSON fails at the caller with a real error, not at the socket",
                  r.get("ok") is False and "bad JSON" in str(r.get("error")),
                  json.dumps(r)[:200])

            print("\nedit — a patch over the stored envelope")
            r = ctl("ext", "integration", "edit", slug,
                    '{"use_when": "the cloud account staging runs under, out of hours"}')
            check("`ext integration edit` answers ok", r.get("ok") is True,
                  json.dumps(r)[:300])
            check("…and the use-when changed on disk",
                  "out of hours" in on_disk(slug), on_disk(slug)[:300])
            r = ctl("ext", "integration", "edit", slug, '{"integration_kind": "mcp"}')
            check("changing the kind in place is REFUSED — an mcp server and a "
                  "command share nothing but a name",
                  r.get("ok") is False and "integration_kind" in str(r.get("error")),
                  json.dumps(r)[:250])
            r = ctl("ext", "integration", "edit", "no-such-integration", '{"name": "x"}')
            check("editing one that isn't there is not_found",
                  r.get("ok") is False and r.get("code") == "not_found",
                  json.dumps(r)[:200])

            print("\ndisable / enable")
            r = ctl("ext", "integration", "disable", slug)
            check("`ext integration disable` answers ok and flips only enabled",
                  r.get("ok") is True and (r.get("item") or {}).get("enabled") is False,
                  json.dumps(r)[:200])
            r = ctl("ext", "integration", "enable", slug)
            check("`ext integration enable` puts it back",
                  (r.get("item") or {}).get("enabled") is True, json.dumps(r)[:200])

            # ── THE RULE ────────────────────────────────────────────────
            print("\nIN-12 — a credential VALUE is never accepted by a verb")
            accepted: list[str] = []
            for word in SPELLINGS:
                calls = (
                    # on the request itself
                    {"verb": "ext", "action": "integration-create", word: PLAIN,
                     "fields": {"name": "Leak A", "integration_kind": "command",
                                "probe": {"run": "true"}}},
                    # on the definition
                    {"verb": "ext", "action": "integration-create",
                     "fields": {"name": "Leak B", "integration_kind": "command",
                                "probe": {"run": "true"}, word: PLAIN}},
                    # on a credential declaration inside it
                    {"verb": "ext", "action": "integration-create",
                     "fields": {"name": "Leak C", "integration_kind": "command",
                                "probe": {"run": "true"},
                                "secrets": [{"key": "token", word: PLAIN}]}},
                    # …and all three again on an edit
                    {"verb": "ext", "action": "integration-edit", "slug": slug,
                     word: PLAIN, "patch": {"use_when": "x"}},
                    {"verb": "ext", "action": "integration-edit", "slug": slug,
                     "patch": {word: PLAIN}},
                    {"verb": "ext", "action": "integration-edit", "slug": slug,
                     "patch": {"secrets": [{"key": "token", word: PLAIN}]}},
                )
                for payload in calls:
                    got = raw(payload)
                    if got.get("ok") is True or PLAIN in json.dumps(got):
                        accepted.append(f"{word}: {json.dumps(got)[:100]}")
            check(f"none of {list(SPELLINGS)} is accepted, on the request, on "
                  f"fields/patch, or on a declaration — by create or by edit",
                  not accepted, "; ".join(accepted[:3]))
            check("…and the value is nowhere under extensions/",
                  PLAIN not in every_file())
            check("…and no half-made item was left behind",
                  on_disk("leak-a") == "" and on_disk("leak-b") == ""
                  and on_disk("leak-c") == "")
            r = raw({"verb": "ext", "action": "integration-create", "token": PLAIN,
                     "fields": {"name": "Leak A", "integration_kind": "command",
                                "probe": {"run": "true"}}})
            check("…and the refusal SAYS so rather than silently dropping the key",
                  "credential" in str(r.get("error")), json.dumps(r)[:250])

            print("\nthe backstops behind that guard, watched failing")
            r = ctl("ext", "integration", "create", json.dumps({
                "name": "Env leak", "integration_kind": "mcp",
                "mcp": {"transport": "stdio", "command": "server",
                        "env": [{"name": "TOKEN", "value": TOKEN}]}}))
            check("a token-shaped literal in mcp.env — a LEGAL place for a "
                  "non-credential value — is refused by the secret lint",
                  r.get("ok") is False and "token" in str(r.get("error")).lower(),
                  json.dumps(r)[:250])
            r = ctl("ext", "integration", "create", json.dumps({
                "name": "Run leak", "integration_kind": "command",
                "probe": {"run": f"check --token {TOKEN}"}}))
            check("a token pasted into probe.run, which no field check looks at, "
                  "is refused by the vault writer's own content lint",
                  r.get("ok") is False, json.dumps(r)[:250])
            check("…as `invalid` (the caller's data) and not `internal`",
                  r.get("code") == "invalid", json.dumps(r)[:250])
            check("…and neither landed anywhere",
                  TOKEN not in every_file()
                  and on_disk("env-leak") == "" and on_disk("run-leak") == "")

            print("\nthe value's own door is unchanged, and still the only one")
            r = ctl("ext", "integration", "secret", "set", slug, "token")
            check("`secret set` over the socket still refuses, in the words the "
                  "design pins", r.get("ok") is False
                  and r.get("error") == integrations.SAY_IT_ON_THE_SCREEN,
                  json.dumps(r)[:200])
            integrations.set_secret(slug, "token", PLAIN, origin="screen")
            check("…while the screen's own call stores it in the KEYCHAIN",
                  keychain.store.get(("ginu", f"ginu/{slug}/token")) == PLAIN,
                  str(sorted(keychain.store))[:200])
            check("…and not in the vault",
                  PLAIN not in every_file())
            st = ctl("ext", "integration", "secret", "status", slug)
            check("…and status reports presence only",
                  st.get("ok") is True and PLAIN not in json.dumps(st),
                  json.dumps(st)[:250])

            print("\nthe screen's door is the SAME door")
            act = srv._acts.get("integration_verb") if hasattr(srv, "_acts") else None
            check("`integration_verb` is registered as an act", act is not None,
                  str(sorted(getattr(srv, "_acts", {})))[:300])
            if act is not None:
                ok, why, *rest = act({"action": "create", "fields": {
                    "name": "From the screen", "integration_kind": "command",
                    "probe": {"run": "true"}}})
                check("…and a create through it lands in the vault",
                      ok is True and bool(on_disk("from-the-screen")),
                      f"{ok} {why}")
                ok, why, *rest = act({"action": "create", "fields": {
                    "name": "Screen leak", "integration_kind": "command",
                    "probe": {"run": "true"}, "token": PLAIN}})
                check("…and it inherits the credential refusal, because there is "
                      "one rulebook and not a screen-side copy of it",
                      ok is False and "credential" in str(why), f"{ok} {why}")
                check("…leaving nothing behind", on_disk("screen-leak") == "")
                ok, why, *rest = act({"action": "delete", "slug": "from-the-screen"})
                check("…and delete through it is the same call too",
                      ok is True and on_disk("from-the-screen") == "", f"{ok} {why}")

            print("\ndelete — the definition, and deliberately not the credential")
            before_keychain = dict(keychain.store)
            r = ctl("ext", "integration", "delete", slug)
            check("`ext integration delete` answers ok", r.get("ok") is True,
                  json.dumps(r)[:200])
            check("…and the file is gone", on_disk(slug) == "")
            check("…and it is out of `ext list`", not any(
                i.get("slug") == slug
                for i in (ctl("ext", "list", "--kind", "integration")
                          .get("items") or [])))
            check("…while the KEYCHAIN entry survives it: a credential taken off "
                  "the machine cannot be brought back by re-creating a file, so "
                  "`secret clear` is the verb for that and stays separate",
                  keychain.store == before_keychain,
                  f"{sorted(before_keychain)} → {sorted(keychain.store)}")

            print("\nthe grammar names them, because they are now real")
            block = ext_index.extensions_mode()
            check("`ext integration create|…` is in the model's grammar",
                  "ext integration " + "|".join(ext_verbs.INTEGRATION_SUBS) in block,
                  block[:600])
            check("taskctl's own list has not drifted from the dispatch",
                  taskctl._INTEGRATION_SUBS == ext_verbs.INTEGRATION_SUBS,
                  f"{taskctl._INTEGRATION_SUBS} != {ext_verbs.INTEGRATION_SUBS}")
            check("every write verb is covered by the hook re-entry refusal",
                  all(f"integration-{s}" in ext_verbs.VAULT_WRITE_ACTIONS
                      for s in ext_verbs.INTEGRATION_SUBS),
                  str(sorted(ext_verbs.VAULT_WRITE_ACTIONS))[:300])

            print("\nprobe|repair|reconnect were dead on the command line too")
            # `on_ext` answered these from task 26 onward, but `taskctl`'s
            # `ext integration` branch demanded `secret` as the first word,
            # so the only door the model is told to use fell straight
            # through to the usage error. That is B1's shape exactly.
            r = ctl("ext", "integration", "reconnect", slug)
            check("`ext integration reconnect` parses and reaches the arming gate",
                  r.get("code") == "confirm" or r.get("code") == "not_found",
                  json.dumps(r)[:250])
            r = ctl("ext", "integration", "nonsense", slug)
            check("…and an unknown sub-verb names the ones that exist",
                  r.get("ok") is False and "create" in str(r.get("error"))
                  and "probe" in str(r.get("error")), json.dumps(r)[:250])

            print("\nand the dispatch entry is what makes all of that work")
            # Empty the tuple — the same thing deleting the `if action in
            # (...)` line would do — and the identical socket call falls
            # through to `unknown ext action`, which is exactly what e2e
            # case X2/integration used to report.
            keep = ext_verbs.INTEGRATION_SUBS
            try:
                ext_verbs.INTEGRATION_SUBS = ()
                r = raw({"verb": "ext", "action": "integration-create",
                         "fields": {"name": "n", "integration_kind": "command",
                                    "probe": {"run": "true"}}})
                check("with the dispatch gone, `integration-create` is unknown",
                      r.get("ok") is False
                      and "unknown ext action" in str(r.get("error")),
                      json.dumps(r)[:200])
            finally:
                ext_verbs.INTEGRATION_SUBS = keep
            r = raw({"verb": "ext", "action": "integration-create",
                     "fields": {"name": "Back Again", "integration_kind": "command",
                                "probe": {"run": "true"}}})
            check("…and putting it back makes the same call work again",
                  r.get("ok") is True, json.dumps(r)[:200])

        finally:
            vs.stop()
            workers_mod.SOCKET_PATH = orig_sock

    print(f"\n{'FAILED' if FAILED else 'all good'}"
          + (f" — {FAILED} check(s)" if FAILED else ""))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
