#!/usr/bin/env python3
"""extensions/25 — the Integrations area module
(`vori/extensions/integrations.py`, Extensions design §3.3, implementation
task 25 `integrationdef`).

Guards, the spec's own list first:
  - a hand-authored `mcp` probe or repair is refused (both are implicit and
    not user-editable; a block someone wrote and vori silently dropped
    would be a lie about what will run)
  - a `command` definition with `repair.interactive: true` forces
    `repair.unattended: false`, in the stored file
  - `secret set` succeeds from a screen-origin call and refuses from a
    voice-origin one with the exact words *"say it on the screen"* (IN-12),
    pushing the integration onto the scratchpad with that field focused

Then the two things that make those true rather than decorative:
  - the verb-dispatch door stamps voice on everything arriving over the
    unix socket and **overwrites** an `origin` the payload supplied, so a
    request cannot talk its way into being screen-origin
  - a credential value never reaches a YAML file: the declaration carries
    `{key, env_var, required, hint}` and nothing else, a hopeful `value:`
    is refused by name, and the bytes on disk after a successful screen-side
    set do not contain the value

The keychain is never the real one: a scratch in-memory backend is
installed into `keyring` before anything runs, so the wrapper
(`vori/storage/secrets.py`) is exercised end to end without the OS
keychain hearing about it. State lives in a scratch `VORI_HOME`.

Run:  python scripts/test_extensions_integration_def.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0

#: Token-shaped on purpose: it must never appear in a file, and the vault's
#: own secret lint would refuse it if it tried to.
TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0" + "kLmNoP"


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def refused(fn, code: str | None = None) -> str:
    """Run `fn`, returning the `HandlerError` message, or '' if it did not
    raise one. `code`, when given, is checked too."""
    from vori.state.registry import HandlerError

    try:
        fn()
    except HandlerError as e:
        if code is not None and e.code != code:
            return f"__WRONG_CODE__ got {e.code!r}, wanted {code!r}: {e.message}"
        return e.message
    return ""


def install_scratch_keychain():
    """Replace the process's keyring backend with an in-memory one. Done
    before the first call so the real macOS keychain is never opened, read
    or written by this test."""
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


MCP_FIELDS = {
    "name": "Playwright",
    "integration_kind": "mcp",
    "use_when": "browser automation — drive a real Chrome page, click, screenshot",
    "mcp": {"transport": "stdio", "command": "npx",
            "args": ["-y", "@playwright/mcp@latest"]},
    "notes": "Chrome MCP blocks on its own OS approval dialog; this one does not.",
}

COMMAND_FIELDS = {
    "name": "Dev account",
    "integration_kind": "command",
    "use_when": "the cloud account the staging pipeline runs under",
    "probe": {"run": "cloudtool whoami", "timeout_s": 20},
    "repair": {"run": "cloudtool login --profile dev", "timeout_s": 300,
               "interactive": True, "unattended": True},
    "secrets": [{"key": "token", "env_var": "CLOUD_TOKEN", "required": True,
                 "hint": "from the account settings page"}],
}


def main() -> int:
    keychain = install_scratch_keychain()

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori import origin
        from vori.extensions import index as ext_index
        from vori.extensions import integrations
        from vori.extensions import verbs as ext_verbs
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)
        vault = report.vault.path

        # ── an mcp integration round-trips ───────────────────────────────
        print("an mcp integration: create, read back, list")
        row = integrations.create_integration(dict(MCP_FIELDS), writer=w, actor="test")
        check("create returns the row", row["name"] == "Playwright", row)
        check("slug derived from name", row["slug"] == "playwright", row["slug"])
        check("kind is integration — the area", row["kind"] == "integration")
        check("integration_kind is mcp — the reach", row["integration_kind"] == "mcp")
        check("the mcp block persisted",
              row["mcp"]["command"] == "npx"
              and row["mcp"]["args"] == ["-y", "@playwright/mcp@latest"], row["mcp"])
        check("notes persisted", row["notes"].startswith("Chrome MCP blocks"))
        fetched = integrations.get_integration("playwright")
        check("get agrees with create", fetched["mcp"] == row["mcp"])
        check("list includes it",
              "playwright" in [r["slug"] for r in integrations.list_integrations()])

        # ── the spec's first case ────────────────────────────────────────
        print("\na hand-authored mcp probe or repair is refused")
        msg = refused(lambda: integrations.create_integration(
            {**MCP_FIELDS, "name": "Handwritten Probe",
             "probe": {"run": "npx @playwright/mcp --version"}},
            writer=w, actor="test"), "invalid")
        check("an mcp probe is refused", msg != "", msg)
        check("the refusal says the probe is the initialize handshake",
              "initialize" in msg, msg)
        check("…and says why a hand-written one is worse than none",
              "never run" in msg, msg)
        check("nothing was written", integrations.get_integration("handwritten-probe") is None)

        msg = refused(lambda: integrations.create_integration(
            {**MCP_FIELDS, "name": "Handwritten Repair",
             "repair": {"run": "pkill -f playwright"}},
            writer=w, actor="test"), "invalid")
        check("an mcp repair is refused", msg != "", msg)
        check("the refusal says the repair is a restart", "restart" in msg, msg)
        check("nothing was written",
              integrations.get_integration("handwritten-repair") is None)

        msg = refused(lambda: integrations.update_integration(
            "playwright", {"probe": {"run": "anything"}}, writer=w, actor="test"),
            "invalid")
        check("an edit cannot smuggle one in either", msg != "", msg)
        check("the stored definition still has no probe",
              not integrations.get_integration("playwright").get("probe"))

        print("the mirror rule: a command integration carrying an mcp block")
        msg = refused(lambda: integrations.create_integration(
            {**COMMAND_FIELDS, "name": "Confused Kind",
             "mcp": {"command": "npx"}}, writer=w, actor="test"), "invalid")
        check("refused, naming the mcp block", msg != "" and "mcp" in msg, msg)

        # ── the spec's second case ───────────────────────────────────────
        print("\ninteractive: true forces unattended: false")
        cmd = integrations.create_integration(dict(COMMAND_FIELDS), writer=w, actor="test")
        check("created", cmd["slug"] == "dev-account", cmd["slug"])
        check("interactive stayed true", cmd["repair"]["interactive"] is True)
        check("unattended was forced to false — asked for true",
              cmd["repair"]["unattended"] is False, cmd["repair"])
        on_disk = (vault / "extensions" / "integrations" / "dev-account.yaml").read_text()
        check("the stored file says so out loud, not just the row",
              "unattended: false" in on_disk, on_disk)

        turned_off = integrations.update_integration(
            "dev-account",
            {"repair": {"run": "cloudtool login --profile dev", "timeout_s": 300,
                        "interactive": False, "unattended": True}},
            writer=w, actor="test")
        check("a non-interactive repair may be unattended",
              turned_off["repair"]["unattended"] is True, turned_off["repair"])
        back_on = integrations.update_integration(
            "dev-account", {"repair": {**turned_off["repair"], "interactive": True}},
            writer=w, actor="test")
        check("turning interactive back on takes unattended down with it",
              back_on["repair"]["unattended"] is False, back_on["repair"])

        print("a command integration needs a probe to be one")
        msg = refused(lambda: integrations.create_integration(
            {"name": "No Probe", "integration_kind": "command"},
            writer=w, actor="test"), "invalid")
        check("refused, naming probe.run", msg != "" and "probe.run" in msg, msg)

        msg = refused(lambda: integrations.create_integration(
            {"name": "Neither Kind", "probe": {"run": "x"}}, writer=w, actor="test"),
            "invalid")
        check("a definition that is neither kind is refused",
              msg != "" and "mcp, command" in msg, msg)

        # ── the spec's third case ────────────────────────────────────────
        print("\nsecret set: screen yes, voice no")
        pushed: list[dict] = []
        integrations.register_scratchpad(pushed.append)

        status = integrations.secret_status("dev-account")
        check("the credential is declared", [s["key"] for s in status["secrets"]] == ["token"])
        check("and is not set yet", status["secrets"][0]["set"] is False)
        check("so it is listed as missing", status["missing"] == ["token"])
        check("the ref is the one the wrapper enforces",
              status["secrets"][0]["ref"] == "ginu/dev-account/token",
              status["secrets"][0]["ref"])

        ok = integrations.set_secret("dev-account", "token", TOKEN, origin=origin.SCREEN)
        check("a screen-origin set succeeds", ok["set"] is True, ok)
        check("the reply carries the ref, never the value",
              TOKEN not in repr(ok) and ok["ref"] == "ginu/dev-account/token", ok)
        check("the value reached the keychain under service 'ginu'",
              keychain.store.get(("ginu", "ginu/dev-account/token")) == TOKEN)
        check("status now says it is set",
              integrations.secret_status("dev-account")["secrets"][0]["set"] is True)
        check("and nothing is missing",
              integrations.secret_status("dev-account")["missing"] == [])
        check("no screen call pushed anything at the user", pushed == [], pushed)

        msg = refused(lambda: integrations.set_secret(
            "dev-account", "token", TOKEN, origin=origin.VOICE), "invalid")
        check("a voice-origin set is refused with the exact words",
              msg == "say it on the screen", repr(msg))
        check("the integration was pushed onto the scratchpad",
              len(pushed) == 1 and pushed[0]["integration"] == "dev-account", pushed)
        check("…with that field focused",
              pushed[0]["focus"] == "token", pushed)
        check("…carrying the hint the user needs to fill it in",
              pushed[0]["hint"] == "from the account settings page", pushed)
        check("the push never carries the value", TOKEN not in repr(pushed), pushed)

        pushed.clear()
        msg = refused(lambda: integrations.set_secret(
            "dev-account", "token", TOKEN, origin="somewhere-else"), "invalid")
        check("an origin nobody recognises is refused too — fail closed",
              msg == "say it on the screen", repr(msg))
        check("and still lands on the scratchpad", len(pushed) == 1, pushed)

        pushed.clear()
        msg = refused(lambda: integrations.set_secret(
            "dev-account", "no-such-key", TOKEN, origin=origin.SCREEN), "not_found")
        check("a credential the integration never declared is a miss",
              msg != "" and "no-such-key" in msg, msg)
        check("…and it says what is declared", "token" in msg, msg)
        check("an undeclared key never reaches the scratchpad", pushed == [], pushed)

        print("clearing carries no value, so voice may do it")
        cleared = integrations.clear_secret("dev-account", "token", origin=origin.VOICE)
        check("cleared", cleared["set"] is False, cleared)
        check("the keychain entry is gone",
              ("ginu", "ginu/dev-account/token") not in keychain.store)
        check("status agrees",
              integrations.secret_status("dev-account")["missing"] == ["token"])

        # ── the marker that makes the rule enforceable ───────────────────
        print("\nthe verb door stamps the origin, and the payload cannot argue")
        from vori import workers

        server = workers.VerbServer(None, on_ext=ext_verbs.on_ext)
        reply = server._dispatch(
            {"verb": "ext", "action": "secret-set", "slug": "dev-account",
             "key": "token"})
        check("a socket-origin secret set is refused",
              reply.get("ok") is False, reply)
        check("…with the same exact words",
              reply.get("error") == "say it on the screen", reply)

        pushed.clear()
        reply = server._dispatch(
            {"verb": "ext", "action": "secret-set", "slug": "dev-account",
             "key": "token", "origin": "screen"})
        check("a payload claiming screen origin does not get one",
              reply.get("error") == "say it on the screen", reply)
        check("…and is pushed onto the scratchpad like any other voice call",
              len(pushed) == 1 and pushed[0]["focus"] == "token", pushed)

        reply = server._dispatch({"verb": "ext", "action": "secret-status",
                                  "slug": "dev-account"})
        check("reading which credentials are set is an ordinary voice verb",
              reply.get("ok") is True and reply.get("missing") == ["token"], reply)
        check("the status reply carries no values", TOKEN not in repr(reply))

        reply = server._dispatch({"verb": "ext", "action": "secret-status",
                                  "slug": "no-such-integration"})
        check("an unknown integration is a clean miss",
              reply.get("ok") is False and reply.get("code") == "not_found", reply)

        integrations.register_scratchpad(None)

        # ── a value never lands in a file ────────────────────────────────
        print("\na credential value has nowhere to live in a definition")
        msg = refused(lambda: integrations.create_integration(
            {"name": "Value In The File", "integration_kind": "command",
             "probe": {"run": "x whoami"},
             "secrets": [{"key": "token", "value": TOKEN}]},
            writer=w, actor="test"), "invalid")
        check("a declaration carrying a value is refused", msg != "", msg)
        check("…saying where the value goes instead",
              "keychain" in msg and "git" in msg, msg)
        check("nothing was written",
              integrations.get_integration("value-in-the-file") is None)

        msg = refused(lambda: integrations.create_integration(
            {"name": "Handwritten Ref", "integration_kind": "command",
             "probe": {"run": "x whoami"},
             "secrets": [{"key": "token", "ref": "ginu/elsewhere/token"}]},
            writer=w, actor="test"), "invalid")
        check("a hand-written ref is refused — it is derived",
              msg != "" and "derived" in msg, msg)

        msg = refused(lambda: integrations.create_integration(
            {"name": "Bad Env Var", "integration_kind": "command",
             "probe": {"run": "x whoami"},
             "secrets": [{"key": "token", "env_var": "cloud token"}]},
            writer=w, actor="test"), "invalid")
        check("a lower-case env var is refused", msg != "", msg)

        on_disk = (vault / "extensions" / "integrations" / "dev-account.yaml").read_text()
        check("the stored declaration is the four fields and no more",
              all(f in on_disk for f in ("key:", "env_var:", "required:", "hint:")), on_disk)
        check("no ref was stored", "ref:" not in on_disk, on_disk)
        check("and no value of any kind reached the file",
              TOKEN not in on_disk and "value:" not in on_disk, on_disk)

        print("an mcp header names a declared secret; it never carries one")
        msg = refused(lambda: integrations.create_integration(
            {"name": "Header Value", "integration_kind": "mcp",
             "mcp": {"transport": "http", "url": "https://example.test/mcp",
                     "headers": [{"name": "Authorization", "value": TOKEN}]}},
            writer=w, actor="test"), "invalid")
        check("a header with a literal value is refused", msg != "", msg)
        check("…pointing at the keychain instead", "keychain" in msg, msg)

        msg = refused(lambda: integrations.create_integration(
            {"name": "Dangling Header", "integration_kind": "mcp",
             "mcp": {"transport": "http", "url": "https://example.test/mcp",
                     "headers": [{"name": "Authorization", "secret": "nope"}]}},
            writer=w, actor="test"), "invalid")
        check("a header naming an undeclared secret is refused",
              msg != "" and "nope" in msg, msg)

        headed = integrations.create_integration(
            {"name": "Remote MCP", "integration_kind": "mcp",
             "use_when": "the hosted server",
             "secrets": [{"key": "token", "env_var": "REMOTE_TOKEN"}],
             "mcp": {"transport": "http", "url": "https://example.test/mcp",
                     "headers": [{"name": "Authorization", "secret": "token"}],
                     "env": [{"name": "REMOTE_REGION", "value": "eu-west-2"}]}},
            writer=w, actor="test")
        check("a header naming a declared secret is accepted",
              headed["mcp"]["headers"][0]["secret"] == "token", headed["mcp"])
        check("a non-secret env literal is accepted",
              headed["mcp"]["env"][0]["value"] == "eu-west-2", headed["mcp"])
        check("the declaration's ref is derived for the reader",
              headed["secrets"][0]["ref"] == "ginu/remote-mcp/token",
              headed["secrets"])

        msg = refused(lambda: integrations.create_integration(
            {"name": "Token In Env", "integration_kind": "mcp",
             "mcp": {"transport": "stdio", "command": "npx",
                     "env": [{"name": "REMOTE_TOKEN", "value": TOKEN}]}},
            writer=w, actor="test"), "invalid")
        check("a token-shaped env literal is refused before the write",
              msg != "" and "keychain" in msg, msg)

        # ── the shape every area shares ──────────────────────────────────
        print("\nstdio and http disagree about what they need")
        msg = refused(lambda: integrations.create_integration(
            {"name": "No Command", "integration_kind": "mcp",
             "mcp": {"transport": "stdio"}}, writer=w, actor="test"), "invalid")
        check("a stdio server with no command is refused",
              msg != "" and "mcp.command" in msg, msg)
        msg = refused(lambda: integrations.create_integration(
            {"name": "Relative Url", "integration_kind": "mcp",
             "mcp": {"transport": "http", "url": "/mcp"}},
            writer=w, actor="test"), "invalid")
        check("an http server with a relative url is refused", msg != "", msg)
        msg = refused(lambda: integrations.create_integration(
            {"name": "Project Scope", "integration_kind": "mcp",
             "mcp": {"transport": "stdio", "command": "npx", "scope": "project"}},
            writer=w, actor="test"), "invalid")
        check("writing into a repo's scope is refused", msg != "", msg)

        print("identity: the slug and the kind are both fixed at create")
        msg = refused(lambda: integrations.update_integration(
            "playwright", {"slug": "something-else"}, writer=w, actor="test"), "invalid")
        check("the slug cannot be changed", msg != "", msg)
        msg = refused(lambda: integrations.update_integration(
            "playwright", {"integration_kind": "command",
                           "probe": {"run": "x"}}, writer=w, actor="test"), "invalid")
        check("nor can the kind", msg != "" and "delete this" in msg, msg)

        msg = refused(lambda: integrations.update_integration(
            "playwright", {"mcp": {"server_name": "new-name",
                                   "transport": "stdio", "command": "npx",
                                   "args": ["-y", "@playwright/mcp@latest"]}},
            writer=w, actor="test"), "invalid")
        check("mcp.server_name cannot be changed", msg != "" and "server_name" in msg, msg)

        msg = refused(lambda: integrations.update_integration(
            "playwright", {"mcp": {"args": ["-y", "@playwright/mcp@latest", "extra"],
                                   "transport": "stdio", "command": "npx"}},
            writer=w, actor="test"), "invalid")
        check("mcp.server_name lock doesn't block other mcp changes", msg == "", msg)

        msg = refused(lambda: integrations.update_integration(
            "playwright", {"mcp": {"transport": "stdio", "command": "npx",
                                   "args": ["-y", "@playwright/mcp@latest"]}},
            writer=w, actor="test"), "invalid")
        check("mcp with omitted server_name still succeeds", msg == "", msg)

        msg = refused(lambda: integrations.create_integration(
            {**MCP_FIELDS, "name": "Another Name", "slug": "playwright"},
            writer=w, actor="test"), "conflict")
        check("a colliding slug is refused", msg != "", msg)

        print("get/update/delete on a slug that never existed")
        check("get returns None", integrations.get_integration("no-such") is None)
        check("update refuses not_found", refused(lambda: integrations.update_integration(
            "no-such", {"notes": "x"}, writer=w, actor="test"), "not_found") != "")
        check("delete refuses not_found", refused(lambda: integrations.delete_integration(
            "no-such", writer=w, actor="test"), "not_found") != "")

        print("\nregisters under [you can reach these]")
        ext_index.reset()
        integrations.register()
        indexed = ext_index.get("integration", "playwright")
        check("the index sees it", indexed is not None)
        check("the index row keeps the use-when the model routes on",
              indexed["use_when"].startswith("browser automation"), indexed["use_when"])
        block = ext_index.extensions_mode()
        check("it renders under the reach heading",
              "[you can reach these]" in block and "Playwright" in block, block)
        check("the grammar says up front that setting a value is a screen action",
              "say it on the screen" in block, block)
        check("no credential declaration leaks into the prompt block",
              "CLOUD_TOKEN" not in block and "ginu/dev-account" not in block, block)

        counts = ext_index.counts()
        check("counted", counts["integration"] ==
              len(integrations.list_integrations()), counts)

        print("\ndelete leaves the keychain alone")
        integrations.set_secret("dev-account", "token", TOKEN, origin=origin.SCREEN)
        integrations.delete_integration("dev-account", writer=w, actor="test")
        check("the definition is gone",
              integrations.get_integration("dev-account") is None)
        check("the credential was not silently taken off the machine",
              keychain.store.get(("ginu", "ginu/dev-account/token")) == TOKEN)
        keychain.store.clear()

        print("\na keychain vori cannot open reads as not-set, never as a failure")
        import keyring
        import keyring.backends.fail

        keyring.set_keyring(keyring.backends.fail.Keyring())
        status = integrations.secret_status("remote-mcp")
        check("status still answers", status["slug"] == "remote-mcp", status)
        check("it says the keychain is unavailable",
              status["keychain_available"] is False, status)
        check("every credential reads as not set",
              all(s["set"] is False for s in status["secrets"]), status)

        ext_index.reset()
        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
