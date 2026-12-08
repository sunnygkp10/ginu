"""state-sync T2 — the two-level keyed diff, against the shared fixtures.

The same directory (`vori-types/fixtures/diff/`) is loaded by
`vori-web/src/store/diff.test.ts`. If only one of the two suites is run,
only one half of the contract is checked — the whole point of the fixtures
is that the server's idea of a patch and the client's idea of a patch are
the same idea.

    python scripts/test_state_diff.py
"""

from __future__ import annotations

import copy
import json
import pathlib
import random
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.state.diff import FULL, apply, diff  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "vori-types" / "fixtures" / "diff"

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def _agents(n: int) -> dict:
    """A registry the size of the real one, built rather than committed.

    The live `agents` slice is 462 records of task PROMPTS, results and
    summaries — the user's work, in plain text. A fixture file of it would put
    all of that in git forever for the sake of a timing number, so the
    shape and the scale are reproduced and the content is not.
    """
    rng = random.Random(0)
    words = ["build", "the", "relay", "diff", "against", "its", "last",
             "sent", "snapshot", "and", "emit", "small", "patches"]
    out = {}
    for i in range(n):
        label = f"task{i:04d}"
        out[label] = {
            "label": label,
            "title": " ".join(rng.choice(words) for _ in range(8)),
            "task": " ".join(rng.choice(words) for _ in range(120)),
            "result": " ".join(rng.choice(words) for _ in range(60)),
            "status": rng.choice(["finished", "queued", "failed"]),
            "updated_at": 1_758_000_000 + i,
            "tail": [" ".join(rng.choice(words) for _ in range(6))
                     for _ in range(3)],
        }
    return out


def main() -> int:
    print("\n\033[1mthe two-level keyed diff (state-sync T2)\033[0m\n")

    names = sorted(p.stem for p in FIXTURES.glob("*.json"))
    check(len(names) >= 10, f"the fixture set is loaded ({len(names)} cases)")

    for name in names:
        fx = json.loads((FIXTURES / f"{name}.json").read_text())
        before, after = fx["before"], fx["after"]
        got = diff(copy.deepcopy(before), copy.deepcopy(after))
        want = fx["expected"]
        check(got == want, f"{name}: diff is exactly the expected patch")
        if want is None:
            continue
        rebuilt = apply(copy.deepcopy(before), got)
        check(rebuilt == after, f"{name}: apply(before, diff) == after")

    # Idempotence, and its ONE exception — this is load-bearing and the
    # design note gets it wrong (§3.4 argues `held >= from` is safe
    # because "a level-2 replace is idempotent", which is true, and then
    # applies the conclusion to every section, which is not).
    #
    # `set`, `del`, `replace` and `drop` are idempotent: applying them onto
    # a state that is already past them is a no-op. A `list` op is NOT —
    # `drop_head: 0, append: [d]` applied twice appends `d` twice. So a
    # patch carrying a `list` section is only safe when the holder is at
    # exactly the version it was computed from. The relay guarantees that
    # (every cursor sits on a ring boundary, §3.5) and the client checks it
    # anyway (`connection.ts`, the `held !== from` branch).
    keyed_ok, list_not = True, []
    for name in names:
        fx = json.loads((FIXTURES / f"{name}.json").read_text())
        patch = fx["expected"]
        if patch is None:
            continue
        once = apply(copy.deepcopy(fx["before"]), patch)
        twice = apply(copy.deepcopy(once), patch)
        if once == twice:
            continue
        if "list" in patch:
            list_not.append(name)
        else:
            keyed_ok = False
    check(keyed_ok,
          "every keyed section (set/del/replace/drop) is idempotent twice over")
    check(bool(list_not),
          f"a list op is NOT idempotent and the fixtures prove it ({list_not})")

    # The property test: random two-level dicts, 200 cases. `apply(before,
    # diff(before, after))` must equal `after` for anything the schema
    # could hold, not only for the shapes somebody thought to write down.
    rng = random.Random(1759)

    def rand_value(depth: int = 0):
        pick = rng.randrange(6 if depth else 5)
        if pick == 0:
            return rng.randrange(-5, 5)
        if pick == 1:
            return rng.choice(["", "a", "bb", "ccc"])
        if pick == 2:
            return rng.choice([True, False, None])
        if pick == 3:
            return [rand_value(depth + 1) for _ in range(rng.randrange(4))]
        if pick == 4:
            return {rng.choice("xyz"): rand_value(depth + 1)
                    for _ in range(rng.randrange(3))}
        return rng.random()

    def rand_slice() -> dict:
        return {rng.choice(["agents", "scratchpad", "mode", "lines", "n"]):
                rand_value() for _ in range(rng.randrange(1, 5))}

    round_trips = 0
    bad = None
    for _ in range(200):
        a, b = rand_slice(), rand_slice()
        d = diff(copy.deepcopy(a), copy.deepcopy(b))
        if d == FULL:
            continue
        got = a if d is None else apply(copy.deepcopy(a), d)
        if got != b:
            bad = (a, b, d, got)
            break
        round_trips += 1
    check(bad is None and round_trips > 150,
          f"apply(before, diff(before, after)) == after over {round_trips} "
          f"random slices")
    if bad is not None:
        print(f"    counterexample: {bad}")

    # A list op is only emitted when it is genuinely a log. k == len(old)
    # would match everything and would be a replace wearing a costume.
    d = diff({"lines": ["a", "b"]}, {"lines": ["z"]})
    check(d == {"replace": {"lines": ["z"]}},
          "a list with nothing of the old one left is a replace, not drop_head")

    # F4/C8: an earlier conversation line gains its `seq` (the T5 tag
    # mutates a past `you`/`header` entry in place). The bounded-log rule
    # alone could only say "replace the list" — 200 lines, ~69 KB on the
    # wire for a one-field change.
    lines = [{"kind": "you" if i % 2 else "header", "text": f"line {i} " * 30}
             for i in range(200)]
    tagged = copy.deepcopy(lines)
    tagged[197]["seq"] = 41
    d = diff({"lines": lines}, {"lines": tagged})
    check(d == {"list": {"lines": {"drop_head": 0, "append": [],
                                   "edit": {"197": tagged[197]}}}},
          "a conversation line tagged in place is one edited item")
    check(len(json.dumps(d)) < 600 and len(json.dumps(tagged)) > 10_000,
          f"...and weighs {len(json.dumps(d))} B against "
          f"{len(json.dumps(tagged))} B for the list")
    check(apply({"lines": copy.deepcopy(lines)}, d)["lines"] == tagged,
          "...and applies back to the tagged list")
    # The same window also appends a line and trims the head at the bound.
    both = copy.deepcopy(tagged)[1:] + [{"kind": "you", "text": "next"}]
    d = diff({"lines": lines}, {"lines": both})
    check(d["list"]["lines"]["drop_head"] == 1
          and list(d["list"]["lines"]["edit"]) == ["196"]
          and d["list"]["lines"]["append"] == [{"kind": "you", "text": "next"}],
          "trim + in-place tag + append in one window is one op")
    check(apply({"lines": copy.deepcopy(lines)}, d)["lines"] == both,
          "...and applies back")
    # F4/C6: one project's task ticks over — the `projects` list used to be
    # replaced whole (~210 KB measured).
    projects = [{"slug": f"p{i}", "tasks": {"open": 3, "rows": [
        {"n": n, "title": "x" * 80, "done": False} for n in range(40)]}}
        for i in range(40)]
    after = copy.deepcopy(projects)
    after[7]["tasks"]["rows"][3]["done"] = True
    d = diff({"projects": projects}, {"projects": after})
    check(list(d.get("list", {}).get("projects", {}).get("edit", {})) == ["7"]
          and "replace" not in d,
          "one project changing in a list of forty is one edited item")
    check(len(json.dumps(d)) * 20 < len(json.dumps(after)),
          f"...at {len(json.dumps(d))} B of {len(json.dumps(after))} B")
    # Too many positions changed, or too short a list: still a replace.
    scrambled = copy.deepcopy(projects)
    for i in range(0, 40, 2):
        scrambled[i]["tasks"]["open"] = 9
    d = diff({"projects": projects}, {"projects": scrambled})
    check("replace" in d, "half the items changed is a replace, not 20 edits")
    d = diff({"q": ["a", "b", "c"]}, {"q": ["a", "X", "c"]})
    check(d == {"replace": {"q": ["a", "X", "c"]}},
          "a list under four retained items is still a replace")
    # F7: a partial-word update is a diff of `partial` alone.
    conv = {"lines": lines, "pending": [], "speaking": {"text": "hi", "cues": [[0.1, 1]]},
            "partial": "hel", "turn_active": True, "turn_tools": ["a"],
            "turn_count": 3, "conversation": {"id": "c", "previous": None}}
    d = diff(conv, dict(conv, partial="hello wor"))
    check(d == {"replace": {"partial": "hello wor"}},
          "a partial-word update is a diff of `partial` and nothing else")

    # Scale: the thing the whole design rests on. One record changed out of
    # 462 must cost one record, and the diff must be cheap enough that it
    # is free beside the deepcopy the snapshot already pays.
    old = {"agents": _agents(462), "scratchpad": {}}
    new = copy.deepcopy(old)
    new["agents"]["task0100"]["status"] = "running"
    del new["agents"]["task0200"]
    new["agents"]["task9999"] = dict(new["agents"]["task0001"], label="task9999")
    t0 = time.perf_counter()
    for _ in range(20):
        d = diff(old, new)
    elapsed_ms = (time.perf_counter() - t0) / 20 * 1000
    whole = len(json.dumps(new))
    patch_bytes = len(json.dumps(d))
    check(set(d) == {"set", "del"}
          and sorted(d["set"]["agents"]) == ["task0100", "task9999"]
          and d["del"]["agents"] == ["task0200"],
          "462 records, two changed and one removed: three records on the wire")
    check(patch_bytes < whole / 100,
          f"the patch is {patch_bytes} bytes against {whole} for the slice "
          f"({whole // max(patch_bytes, 1)}×)")
    check(elapsed_ms < 20,
          f"the diff costs {elapsed_ms:.2f} ms on 462 records")
    check(apply(copy.deepcopy(old), d) == new,
          "the 462-record patch applies back to the new snapshot exactly")

    print(f"\n  {len(FAILS)} failed\n" if FAILS
          else "\n  all passed\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
