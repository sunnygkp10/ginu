"""vori/shell/registry.py — the durable set, groups, ordering, and the
reconcile pass against REAL tmux (design.md §4). The CRUD half is tested
against a scratch JSON file; reconcile is tested against real tmux sessions,
because the whole point of that pass is "does this survive contact with
what tmux actually has running", which a mock cannot answer.

    python scripts/test_shell_registry.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.config import CFG  # noqa: E402
from vori.shell import registry, tmux  # noqa: E402

# A private tmux socket, not the shared default one — see the identical
# comment in test_shell_verbs.py.
# `reconcile()` here deliberately adopts whatever `vori-*` sessions it can
# see (that's the behaviour under test); on a private per-run socket the
# only sessions it can ever see are the ones this test itself created.
# `private_socket()` also arms the watchdog that kills this server if the run
# is `kill -9`'d before the `finally` can run (scripts/tmux_testkit.py).
from tmux_testkit import private_socket, release  # noqa: E402

SOCK = private_socket()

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


def probe_slug() -> str:
    return f"test-{uuid.uuid4().hex[:8]}"


print("\n  shells: add, rename, group, reorder, remove\n")

path = scratch_path()
r = registry.Registry(path=path)

check("starts empty", r.list_shells(), [])
s1 = r.add_shell(name="notes", tmux_session="vori-notes", cwd="/tmp/a")
s2 = r.add_shell(name="build", tmux_session="vori-build", cwd="/tmp/b")
check("two shells recorded", len(r.list_shells()), 2)
check("ids are distinct", s1.id != s2.id, True)
check("sort keys are assigned in creation order", (s1.sort_key, s2.sort_key), (0.0, 1.0))
check("new shells default to running", s1.status, registry.RUNNING)
check("a shell add_shell creates is stamped CREATED provenance, not guessed later",
      s1.provenance, registry.CREATED)
check("a freshly created shell has no death time", s1.died_at, 0.0)
check("get_shell finds it by id", r.get_shell(s1.id).name, "notes")
check("get_shell on an unknown id is None", r.get_shell("nope"), None)

check_true("rename_shell reports success", r.rename_shell(s1.id, "notes-renamed"))
check("...and it sticks", r.get_shell(s1.id).name, "notes-renamed")
check("rename on an unknown id reports failure", r.rename_shell("nope", "x"), False)

grp = r.add_group(name="side project", kind="custom")
check_true("set_group reports success", r.set_group(s1.id, grp.id))
check("...and the shell carries the group's id", r.get_shell(s1.id).group, grp.id)

r.touch_input(s2.id, when=123.0)
check("touch_input stamps last_input_at", r.get_shell(s2.id).last_input_at, 123.0)

r.reorder_shells([s2.id, s1.id])
check("reorder puts the given ids first, in order",
      (r.get_shell(s2.id).sort_key, r.get_shell(s1.id).sort_key), (0.0, 1.0))

check_true("remove_shell reports success", r.remove_shell(s2.id))
check("...and it's gone", len(r.list_shells()), 1)
check("removing again reports failure", r.remove_shell(s2.id), False)

print("\n  groups: rename cascades by id, remove ungroups its members\n")

check_true("rename_group reports success", r.rename_group(grp.id, "renamed project"))
check("the shell's group id is untouched by the rename", r.get_shell(s1.id).group, grp.id)
check("the group's own name changed", r.get_group(grp.id).name, "renamed project")

check_true("remove_group reports success", r.remove_group(grp.id))
check("its member is ungrouped, not orphaned pointing at a dead id",
      r.get_shell(s1.id).group, "")
check("the group is really gone", r.list_groups(), [])

print("\n  persistence: a fresh Registry reads back exactly what was written\n")

r2 = registry.Registry(path=path)
check("shell count survives a reload", len(r2.list_shells()), len(r.list_shells()))
check("field values survive a reload", r2.get_shell(s1.id).name, "notes-renamed")

with open(path) as f:
    on_disk = json.load(f)
check("the file has exactly the two top-level keys", sorted(on_disk.keys()),
      ["groups", "shells"])

print("\n  a corrupt or missing file is a quiet empty registry, not a crash\n")

missing = registry.Registry(path=os.path.join(tempfile.mkdtemp(), "nope.json"))
check("a missing file starts empty", missing.list_shells(), [])

garbage_path = scratch_path()
with open(garbage_path, "w") as f:
    f.write("{not valid json")
garbage = registry.Registry(path=garbage_path)
check("invalid json starts empty rather than raising", garbage.list_shells(), [])

tolerant_path = scratch_path()
with open(tolerant_path, "w") as f:
    json.dump({"shells": [{"id": "x", "name": "n", "tmux_session": "vori-x",
                           "cwd": "/tmp", "from_the_future": "ignored"},
                          {"name": "missing an id — unreadable"}],
              "groups": []}, f)
tolerant = registry.Registry(path=tolerant_path)
check("an unknown field is dropped rather than crashing the load",
      len(tolerant.list_shells()), 1)
check("...and the readable record's known fields still land",
      tolerant.get_shell("x").name, "n")

print("\n  reconcile against REAL tmux\n")

recorded_alive_slug = probe_slug()
recorded_dead_slug = probe_slug()
adoptable_slug = probe_slug()

recorded_alive = tmux.session_name(recorded_alive_slug)
recorded_dead = tmux.session_name(recorded_dead_slug)
adoptable = tmux.session_name(adoptable_slug)

work_a = tempfile.mkdtemp()
work_c = tempfile.mkdtemp()


def mine(*slugs) -> list:
    """The real tmux server is host-wide, not scoped to this test or this
    worktree — other `vori-*` sessions can legitimately be running at the
    same time (this machine had a `vori-spike` session mid-run, from
    unrelated work). `list_sessions()` stays a real call; this only narrows
    the result to the names THIS test created, so the reconcile assertions
    below are exact regardless of what else is on the server."""
    names = {tmux.session_name(s) for s in slugs}
    return [s for s in tmux.list_sessions() if s.name in names]


try:
    tmux.new_session(recorded_alive_slug, cols=80, rows=24, cwd=work_a)
    tmux.new_session(adoptable_slug, cols=80, rows=24, cwd=work_c)
    # recorded_dead_slug is deliberately never created in tmux at all — a
    # record whose session never existed behaves the same, for reconcile's
    # purposes, as one that existed and exited.

    rpath = scratch_path()
    reg = registry.Registry(path=rpath)
    alive_rec = reg.add_shell(name="alive", tmux_session=recorded_alive, cwd=work_a)
    dead_rec = reg.add_shell(name="dead", tmux_session=recorded_dead, cwd="/tmp")

    # The default path (no `sessions=` override) really does call
    # `tmux.list_sessions()` — exercised here on a throwaway registry so it
    # doesn't disturb the controlled sequence `reg` runs below, and checked
    # by content rather than count: whatever else is on the shared server
    # is real and out of this test's control.
    default_reg = registry.Registry(path=scratch_path())
    default_reg.add_shell(name="alive", tmux_session=recorded_alive, cwd=work_a)
    default_reg.reconcile()
    check("the default (unfiltered) path finds our session and confirms it alive",
          default_reg.list_shells()[0].status, registry.RUNNING)

    result = reg.reconcile(sessions=mine(
        recorded_alive_slug, recorded_dead_slug, adoptable_slug))

    check("the live session is confirmed alive", alive_rec.id in result.alive, True)
    check("...and its status is running", reg.get_shell(alive_rec.id).status,
          registry.RUNNING)
    check("the missing session is marked dead", dead_rec.id in result.dead, True)
    check("...and the record is KEPT, not deleted (assumption 21)",
          reg.get_shell(dead_rec.id) is not None, True)
    check("...with status dead", reg.get_shell(dead_rec.id).status, registry.DEAD)
    check("...and its lifetime end is stamped, not left at 0",
          reg.get_shell(dead_rec.id).died_at > 0.0, True)
    dead_died_at_first = reg.get_shell(dead_rec.id).died_at

    adopted_rec = next(
        (r for r in reg.list_shells() if r.tmux_session == adoptable), None)
    check_true("the unrecorded vori-* session was adopted", adopted_rec is not None)
    check("adopted shell id is reported in the reconcile result",
          adopted_rec.id in result.adopted, True)
    check("adopted shell is named from its pane_current_path",
          adopted_rec.name, os.path.basename(os.path.realpath(work_c)))
    check("adopted shell starts ungrouped", adopted_rec.group, "")
    check("adopted shell reads as running", adopted_rec.status, registry.RUNNING)
    check("adopted shell is stamped ADOPTED provenance at construction, "
          "not inferred later from its tmux_session name",
          adopted_rec.provenance, registry.ADOPTED)
    check("a shell reconcile() creates is CREATED provenance, distinct from adoption",
          alive_rec.provenance, registry.CREATED)
    check("adopted shell has no death time while alive", adopted_rec.died_at, 0.0)

    check("exactly the one adoptee landed, nothing else on the server leaked in",
          len(reg.list_shells()), 3)

    # A second reconcile against the same live tmux state must be a no-op,
    # not a second adoption of the same session.
    result2 = reg.reconcile(sessions=mine(
        recorded_alive_slug, recorded_dead_slug, adoptable_slug))
    check("re-reconciling doesn't adopt the same session twice",
          len(reg.list_shells()), 3)
    check("...and the already-adopted shell isn't reported as newly adopted again",
          result2.adopted, [])
    check("re-reconciling a still-dead record doesn't move its death time",
          reg.get_shell(dead_rec.id).died_at, dead_died_at_first)

    # Persistence: reconcile's verdicts actually land on disk.
    reloaded = registry.Registry(path=rpath)
    check("the dead status survives a reload", reloaded.get_shell(dead_rec.id).status,
          registry.DEAD)
    check("its lifetime end survives a reload too",
          reloaded.get_shell(dead_rec.id).died_at, dead_died_at_first)
    check("the adoption survives a reload",
          any(r.tmux_session == adoptable for r in reloaded.list_shells()), True)
    check("...with its provenance intact",
          next(r for r in reloaded.list_shells()
               if r.tmux_session == adoptable).provenance, registry.ADOPTED)

    # Kill the previously-alive session and reconcile again: it must flip
    # to dead without vanishing.
    tmux.kill(recorded_alive_slug)
    result3 = reg.reconcile(sessions=mine(
        recorded_alive_slug, recorded_dead_slug, adoptable_slug))
    check("a session that dies between reconciles is caught on the next pass",
          alive_rec.id in result3.dead, True)
    check("...its record still isn't deleted", reg.get_shell(alive_rec.id) is not None,
          True)
    check("...and its lifetime end is stamped fresh on the transition",
          reg.get_shell(alive_rec.id).died_at > 0.0, True)
finally:
    tmux.kill(recorded_alive_slug)
    tmux.kill(recorded_dead_slug)
    tmux.kill(adoptable_slug)
    release(SOCK)      # server, socket file and watchdog, deterministically

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
