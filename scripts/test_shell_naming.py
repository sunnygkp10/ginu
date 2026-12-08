"""Shell naming (shell-redesign D7, T1.5): a create with no name is called
after its folder (`api`, then `api 2`), auto-title follows the folder and
never the running command, a typed name always wins and is never
overwritten, and the numbering makes a manually closed shell's number
reusable while a shell that merely stopped or was lost does not free its
name (the record is KEPT).

    python scripts/test_shell_naming.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True
# A private tmux socket — see the identical comment in test_shell_verbs.py
# and test_shell_registry.py. Only section C below touches real tmux.
from tmux_testkit import private_socket, release  # noqa: E402

SOCK = private_socket()

from vori.shell import registry as shell_registry  # noqa: E402
from vori.shell import tmux  # noqa: E402
from vori.shell import verbs as shell_verbs  # noqa: E402
from vori.shell.manager import ShellManager  # noqa: E402
from vori.state import runtime  # noqa: E402
from vori.state.registry import Registry as StateRegistry  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def check_true(name: str, cond) -> None:
    check(name, bool(cond), True)


def scratch_path() -> str:
    return os.path.join(tempfile.mkdtemp(), "shells.json")


def wait_for(pred, timeout: float = 5.0, step: float = 0.2):
    """Poll `pred()` (re-running `mgr.refresh()`/`mgr.sync()` each try) until
    it's truthy or the timeout lapses — a freshly spawned login shell can
    still be running its own rc files (oh-my-zsh, a prompt plugin) for a
    moment, during which `pane_current_command` legitimately isn't the shell
    itself yet."""
    end = time.time() + timeout
    while True:
        if pred():
            return True
        if time.time() >= end:
            return False
        mgr.refresh()
        mgr.sync()
        time.sleep(step)


print("\n  folder_name / unique_name / auto_title — pure functions\n")

check("a folder names the shell", shell_registry.folder_name("/Users/x/code/api"), "api")
check("a trailing slash does not empty the name",
      shell_registry.folder_name("/Users/x/code/api/"), "api")
check("the root has no folder, so a bare word rather than an empty title",
      shell_registry.folder_name("/"), "shell")
check("no existing names: the folder name as it is",
      shell_registry.unique_name("api", []), "api")
check("a duplicate becomes `api 2`",
      shell_registry.unique_name("api", ["api"]), "api 2")
check("the lowest free number is used, a gap before a new high one",
      shell_registry.unique_name("api", ["api", "api 3"]), "api 2")
check("a contiguous run continues past the top",
      shell_registry.unique_name("api", ["api", "api 2"]), "api 3")
check("an unrelated name is ignored",
      shell_registry.unique_name("api", ["web", "api 2"]), "api")

check("auto-title is the folder", shell_registry.auto_title("/Users/x/projects/orbit"), "orbit")
check("...and nothing else: there is no command argument to switch it to npm",
      shell_registry.auto_title.__code__.co_varnames[:shell_registry.auto_title.__code__.co_argcount],
      ("cwd",))
check("nothing at all falls back to a bare word", shell_registry.auto_title(""), "shell")
check_true("`api 2` still counts as api's own name (auto-title must not undo the number)",
           shell_registry.is_folder_name("api", "api 2"))
check("...but `api 2x` and `apix` do not",
      (shell_registry.is_folder_name("api", "api 2x"), shell_registry.is_folder_name("api", "apix")),
      (False, False))

print("\n  user_named — the registry's own record of a typed name\n")

reg = shell_registry.Registry(path=scratch_path())
auto_rec = reg.add_shell(name="api", tmux_session="vori-a", cwd="/tmp",
                          user_named=False)
check("add_shell defaults user_named True (an old shells.json with no such "
      "key must not start auto-retitling every shell it has)",
      reg.add_shell(name="explicit", tmux_session="vori-b", cwd="/tmp").user_named,
      True)
check("...but a create with no name is stamped False", auto_rec.user_named, False)

check_true("set_auto_name writes an unnamed record",
           reg.set_auto_name(auto_rec.id, "npm"))
check("...and the name lands", reg.get_shell(auto_rec.id).name, "npm")
check("set_auto_name is a no-op when the title hasn't changed",
      reg.set_auto_name(auto_rec.id, "npm"), False)
check("set_auto_name on an unknown id reports failure",
      reg.set_auto_name("nope", "x"), False)

check_true("rename_shell reports success", reg.rename_shell(auto_rec.id, "My work"))
check("...and marks the record user_named", reg.get_shell(auto_rec.id).user_named, True)
check("auto-title can no longer touch a renamed record",
      reg.set_auto_name(auto_rec.id, "vim"), False)
check("...the typed name survives the refused write",
      reg.get_shell(auto_rec.id).name, "My work")

print("\n  numbering: a close frees its number, a natural death does not\n")

num_reg = shell_registry.Registry(path=scratch_path())


def names() -> list[str]:
    return [r.name for r in num_reg.list_shells()]


def next_api() -> str:
    return shell_registry.unique_name("api", names())


n1 = next_api()
r1 = num_reg.add_shell(name=n1, tmux_session="vori-n1", cwd="/tmp", user_named=False)
n2 = next_api()
r2 = num_reg.add_shell(name=n2, tmux_session="vori-n2", cwd="/tmp", user_named=False)
check("two creates in one folder are `api` and `api 2`", (n1, n2), ("api", "api 2"))

# A process exiting on its own is reconcile()'s DEAD-but-KEPT case
# (registry.py assumption 21) — simulated here directly rather than through
# a real tmux death, since only the KEPT-record consequence for numbering
# is under test, not reconcile itself (already covered end to end in
# test_shell_registry.py).
next(r for r in num_reg.shells if r.id == r2.id).status = shell_registry.DEAD
check("a record that merely died and was KEPT still occupies its number",
      next_api(), "api 3")

check_true("remove_shell (what shell.close does) reports success",
           num_reg.remove_shell(r1.id))
check("a manually closed shell's number frees up even though the "
      "dead-but-kept one next to it does not",
      next_api(), "api")

print("\n  live: shell.create, auto-title against real tmux, a rename that sticks\n")

pre = tmux.preflight()
if not pre.ok:
    print(f"  tmux unavailable, skipping: {pre.hint}\n")
    release(SOCK)
    CFG.STATE_STORE = False
    print()
    ok = sum(_results)
    print(f"  {ok}/{len(_results)} passed\n")
    sys.exit(0 if ok == len(_results) else 1)

runtime.reset()
tmp = tempfile.mkdtemp(prefix="shellnaming-")
work_auto = os.path.join(tmp, "auto-title-me")
os.makedirs(work_auto, exist_ok=True)
live_reg = shell_registry.Registry(path=os.path.join(tmp, "shells.json"))
mgr = ShellManager(registry=live_reg,
                    complain=lambda m: print(f"    \033[2m{m}\033[0m"))
mgr.sync()
state_reg = StateRegistry()
shell_verbs.register(state_reg, mgr)
created_slugs: list[str] = []

try:
    # Checked immediately, before the create handler's own `manager.refresh()`
    # — enqueued at the very end of the handler, for the separate work thread —
    # has any chance to run: this is the un-auto-titled moment, same assumption
    # verbs.py's own comment makes about `reconcile()` racing a second create.
    result = state_reg.run_command("shell.create", {"cwd": work_auto})
    auto_id = result["id"]
    rec = live_reg.get_shell(auto_id)
    created_slugs.append(tmux.slug_of(rec.tmux_session))
    folder = os.path.basename(work_auto)
    check("a create with no name is named after its folder", rec.name, folder)
    check("...not user_named, so auto-title may still follow the folder",
          rec.user_named, False)

    twin = state_reg.run_command("shell.create", {"cwd": work_auto})["id"]
    created_slugs.append(tmux.slug_of(live_reg.get_shell(twin).tmux_session))
    check("a second create in the same folder is numbered",
          live_reg.get_shell(twin).name, folder + " 2")
    mgr.refresh(reconcile=True)
    mgr.sync()
    time.sleep(0.5)
    mgr.refresh()
    mgr.sync()
    check("a refresh does not undo the number (auto-title leaves `api 2` alone)",
          live_reg.get_shell(twin).name, folder + " 2")

    other = os.path.join(tmp, "elsewhere")
    os.makedirs(other, exist_ok=True)
    tmux.send_keys(tmux.slug_of(rec.tmux_session), f"cd {other}")
    followed = wait_for(lambda: live_reg.get_shell(auto_id).name == "elsewhere")
    check_true("auto-title follows a cd "
               f"(saw {live_reg.get_shell(auto_id).name!r})", followed)

    ok = tmux.send_keys(tmux.slug_of(rec.tmux_session), "cat")
    check_true("started a real foreground `cat` in the pane", ok)
    time.sleep(0.5)
    mgr.refresh()
    mgr.sync()
    check("a command running does NOT retitle the shell — the name stays its folder",
          live_reg.get_shell(auto_id).name, "elsewhere")

    ack = state_reg.run_command("shell.rename", {"id": auto_id, "name": "Keep me"})
    check("shell.rename acks the new id", ack["id"], auto_id)
    check("...and the name took", live_reg.get_shell(auto_id).name, "Keep me")

    # `cat` is still the live foreground command here — if auto-title didn't
    # respect user_named, this refresh would overwrite straight back to "cat".
    mgr.refresh()
    mgr.sync()
    check("a name the user typed survives a refresh even while the old "
          "auto-title trigger (cat) is still the thing actually running",
          live_reg.get_shell(auto_id).name, "Keep me")

    # The first `api` is ended: its twin keeps `api 2` rather than quietly
    # changing name behind the user's back.
    state_reg.run_command("shell.close", {"id": auto_id})
    mgr.refresh(reconcile=True)
    mgr.sync()
    time.sleep(0.3)
    mgr.refresh()
    mgr.sync()
    check("a numbered shell keeps its number when the original goes",
          live_reg.get_shell(twin).name, folder + " 2")
finally:
    try:
        mgr.shutdown()
    except Exception:
        pass
    for slug in created_slugs:
        try:
            tmux.kill(slug)
        except Exception:
            pass
    release(SOCK)

CFG.STATE_STORE = False
runtime.reset()

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
