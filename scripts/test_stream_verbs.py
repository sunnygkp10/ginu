#!/usr/bin/env python3
"""`work stream` verbs — list, own, park, promote (session-continuity step 5b).

Exercises `VoiceSession._work_stream_verb` (`vori/session.py`) against a scratch
vault, over a real `Work` instance and the streams module Step 5a already
merged. Pins user-visible behaviour: what each verb returns and what state
the stream file ends in — not internal call graphs.

Run:  .venv/bin/python scripts/test_stream_verbs.py
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

os.environ["VORI_VERIFY"] = "0"

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    mark = "\033[32mok\033[0m" if ok else "\033[31mFAIL\033[0m"
    print(f"  {mark}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        from vori import session as session_mod
        from vori import streams as streams_mod
        from vori import work as work_mod
        from vori.storage import bootstrap
        from vori.storage.index import Index
        from vori.storage.writer import VaultWriter

        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx)
        work = work_mod.Work(vault=v, writer=w, index=idx)
        # a real VoiceSession without running its (heavy, audio-wired)
        # __init__ — the stream verbs only ever touch `self._work`.
        s = object.__new__(session_mod.VoiceSession)
        s._work = work

        print("own — mints a loose stream when nothing matches")
        r = s._work_stream_verb({"sub": "own", "name": "Nightwatch"})
        check("ok", r.get("ok") is True, str(r))
        check("minted loose", r.get("kind") == "loose" and r.get("minted") is True, str(r))
        check("offered promotion once", r.get("offer_promote") is True, str(r))
        rec = next(x for x in streams_mod.all() if x.slug == "nightwatch")
        check("state owned on disk", rec.state == "owned", rec.state)
        check("owned_at stamped", rec.owned_at > 0, str(rec.owned_at))
        check("active stream set", work.active_stream() == "nightwatch",
              work.active_stream())

        print("own — an existing vault project with no stream mints kind:project")
        ok, slug = work.project_create(name="Billing Core", problem="get paid")
        check("fixture project created", ok, str(slug))
        r = s._work_stream_verb({"sub": "own", "name": "Billing Core"})
        check("ok", r.get("ok") is True, str(r))
        check("minted project-backed", r.get("kind") == "project" and r.get("minted") is True,
              str(r))
        check("slug equals project slug", r.get("slug") == "billing-core", str(r))
        rec = next(x for x in streams_mod.all() if x.slug == "billing-core")
        check("kind project on disk", rec.kind == "project", rec.kind)
        check("project field set", rec.project == "billing-core", rec.project)

        print("own — a second call on an existing stream re-owns it, not a duplicate")
        before = len(streams_mod.all())
        r = s._work_stream_verb({"sub": "own", "name": "nightwatch"})
        check("ok", r.get("ok") is True, str(r))
        check("not minted again", r.get("minted") is False, str(r))
        check("no duplicate file", len(streams_mod.all()) == before, str(len(streams_mod.all())))

        print("park — sets state:parked and parked_at, drops it as active")
        check("nightwatch is active before park", work.active_stream() == "nightwatch",
              work.active_stream())
        r = s._work_stream_verb({"sub": "park", "name": "Nightwatch"})
        check("ok", r.get("ok") is True, str(r))
        rec = next(x for x in streams_mod.all() if x.slug == "nightwatch")
        check("state parked on disk", rec.state == "parked", rec.state)
        check("parked_at stamped", rec.parked_at > 0, str(rec.parked_at))
        check("no longer the active stream", work.active_stream() != "nightwatch",
              work.active_stream())

        print("park — an unknown name refuses rather than guessing")
        r = s._work_stream_verb({"sub": "park", "name": "does-not-exist"})
        check("refused", r.get("ok") is False, str(r))

        print("list — returns every stream, parked ones labelled")
        r = s._work_stream_verb({"sub": "list"})
        check("ok", r.get("ok") is True, str(r))
        rows = {row["slug"]: row for row in r.get("streams", [])}
        check("both streams present", set(rows) == {"nightwatch", "billing-core"}, str(rows.keys()))
        check("parked stream labelled", "(parked)" in rows["nightwatch"]["label"],
              rows["nightwatch"]["label"])
        check("owned stream not labelled parked",
              "(parked)" not in rows["billing-core"]["label"],
              rows["billing-core"]["label"])

        print("promote — refuses until a matching vault project exists")
        r = s._work_stream_verb({"sub": "own", "name": "Roadmap Later"})
        check("mints another loose stream", r.get("ok") is True and r.get("kind") == "loose",
              str(r))
        r = s._work_stream_verb({"sub": "promote", "name": "Roadmap Later"})
        check("refused with no project yet", r.get("ok") is False, str(r))
        rec = next(x for x in streams_mod.all() if x.slug == "roadmap-later")
        check("still loose on disk", rec.kind == "loose", rec.kind)

        print("promote — flips loose to project once one exists")
        ok, slug = work.project_create(name="Roadmap Later", problem="ship it eventually")
        check("fixture project created", ok, str(slug))
        r = s._work_stream_verb({"sub": "promote", "name": "Roadmap Later"})
        check("ok", r.get("ok") is True, str(r))
        rec = next(x for x in streams_mod.all() if x.slug == "roadmap-later")
        check("kind flipped to project", rec.kind == "project", rec.kind)
        check("project field set", rec.project == "roadmap-later", rec.project)

        print("promote — a second call on an already-promoted stream refuses")
        r = s._work_stream_verb({"sub": "promote", "name": "Roadmap Later"})
        check("refused, already promoted", r.get("ok") is False, str(r))

        # ------------------------------------------------------------------
        # The register. Q1: no ceiling, warn and name. Q3: no
        # done-when gate, and the session may close on its own judgement so
        # long as it says so.
        # ------------------------------------------------------------------
        from vori import clock, outbound as outbound_mod
        s._outbound = outbound_mod.OutboundQueue()
        s._pool = None

        print("own — never refuses on count; it warns, and the warning NAMES")
        for i in range(20):
            r = s._work_stream_verb({"sub": "own", "name": f"Thing {i}"})
            check(f"own #{i + 1} is allowed", r.get("ok") is True, str(r))
            if i + 1 < 9:            # 3 pre-existing + i+1 new
                check(f"...and is silent at {i + 4} owned",
                      "warning" not in r, str(r.get("warning")))
        check("the twentieth own still succeeded", r.get("ok") is True, str(r))
        check("past twelve it warns", bool(r.get("warning")), str(r))
        check("...and the warning names entries, not just a count",
              "'" in r.get("warning", ""), r.get("warning", ""))
        _warn = r.get("warning", "")
        _stalest = sorted((x for x in streams_mod.all() if x.state == "owned"),
                          key=lambda x: x.touched_at or x.owned_at)[:3]
        check("...naming the three stalest by touched_at, in that order",
              [x.name for x in _stalest]
              == [n for n in (x.name for x in streams_mod.all())
                  if f"'{n}'" in _warn]
              and _warn.index(f"'{_stalest[0].name}'")
                  < _warn.index(f"'{_stalest[2].name}'"),
              f"{_warn} vs {[x.name for x in _stalest]}")
        check("...and says nothing is blocked",
              "Nothing is blocked" in r.get("warning", ""), r.get("warning"))

        print("own — a missing done-when is recorded, never refused")
        r = s._work_stream_verb({"sub": "own", "name": "No Test Yet"})
        check("allowed with no done-when", r.get("ok") is True, str(r))
        check("...but the model is told to fill one in",
              r.get("done_when_missing") is True, str(r))
        r = s._work_stream_verb({"sub": "own", "name": "Beta Sign-in",
                                 "done_when": "the shipped app signs in "
                                              "against beta, end to end"})
        check("a done-when is stored", r.get("ok") is True, str(r))
        rec = next(x for x in streams_mod.all() if x.slug == "beta-sign-in")
        check("...on disk", rec.done_when.startswith("the shipped app"),
              rec.done_when)
        check("...and no missing flag", "done_when_missing" not in r, str(r))

        print("park / done / touch default to the active stream")
        check("beta-sign-in is active after own",
              work.active_stream() == "beta-sign-in", work.active_stream())
        r = s._work_stream_verb({"sub": "touch", "name": "",
                                 "note": "waiting on the redeploy"})
        check("touch with no name takes the active one",
              r.get("slug") == "beta-sign-in", str(r))
        rec = next(x for x in streams_mod.all() if x.slug == "beta-sign-in")
        check("...the note replaced the body",
              rec.body == "waiting on the redeploy", rec.body)
        check("...and it is still owned — touch moves nothing else",
              rec.state == "owned", rec.state)
        r = s._work_stream_verb({"sub": "park", "name": ""})
        check("park with no name takes the active one",
              r.get("slug") == "beta-sign-in", str(r))
        check("...and clears it as active", work.active_stream() == "",
              work.active_stream())
        r = s._work_stream_verb({"sub": "park", "name": ""})
        check("park with no name and nothing active REFUSES rather than "
              "picking", r.get("ok") is False, str(r))
        check("...and says why", "active stream" in r.get("error", ""),
              str(r))

        print("done — closes without deleting, and keeps the id")
        s._work_stream_verb({"sub": "own", "name": "Beta Sign-in"})
        rec = next(x for x in streams_mod.all() if x.slug == "beta-sign-in")
        check("own puts a parked stream back", rec.state == "owned", rec.state)
        check("...keeping the done-when it already had",
              rec.done_when.startswith("the shipped app"), rec.done_when)
        r = s._work_stream_verb({"sub": "done", "name": "Beta Sign-in"})
        check("ok", r.get("ok") is True, str(r))
        rec = next(x for x in streams_mod.all() if x.slug == "beta-sign-in")
        check("state done on disk", rec.state == "done", rec.state)
        check("done_at stamped", rec.done_at > 0, str(rec.done_at))
        check("the file is still there — never deleted",
              os.path.exists(os.path.join(
                  tmp, "vault", "streams", "beta-sign-in.md")), True)
        check("active cleared", work.active_stream() != "beta-sign-in",
              work.active_stream())
        check("the user's own `done` says nothing out loud — the user already knows",
              len(s._outbound) == 0, str(s._outbound.snapshot()))

        print("done --judgement — allowed, and never silent")
        s._work_stream_verb({"sub": "own", "name": "Old Spike"})
        r = s._work_stream_verb({"sub": "done", "name": "Old Spike",
                                 "why": "the spike it was for merged as "
                                        "a1b2c3d",
                                 "judgement": True})
        check("the session may close it itself", r.get("ok") is True, str(r))
        check("...and reports that it announced it",
              r.get("announced") is True, str(r))
        items = s._outbound.snapshot()
        check("exactly one receipt is queued", len(items) == 1, str(len(items)))
        check("...naming the entry", "Old Spike" in items[0].text, items[0].text)
        check("...and why", "merged as a1b2c3d" in items[0].text, items[0].text)
        check("...and how to reverse it", "stream own" in items[0].text,
              items[0].text)
        check("...tagged so the pause rescue finds it",
              items[0].tag == "stream:old-spike", items[0].tag)
        check("...ref'd so the driving door will NOT spend it silently",
              items[0].ref == "stream_closed", items[0].ref)
        check("...and it cannot expire", items[0].expires_at == float("inf"),
              str(items[0].expires_at))
        check("the receipt is not 'driving' — it is a line for the user",
              s._outbound.take_driving() is None, True)
        check("...so it is still on the queue", len(s._outbound), 1)

        print("list — stalest owned first, parked labelled and counted, "
              "done hidden")
        r = s._work_stream_verb({"sub": "list"})
        shown = [row["slug"] for row in r["streams"]]
        check("a done stream is not in the default list",
              "beta-sign-in" not in shown, str(shown))
        check("...but it is counted", r["done"] >= 2, str(r["done"]))
        r2 = s._work_stream_verb({"sub": "list", "all": True})
        check("--all shows it", "beta-sign-in" in
              [row["slug"] for row in r2["streams"]])
        _dlabel = next(row["label"] for row in r2["streams"]
                       if row["slug"] == "beta-sign-in")
        check("...labelled done", _dlabel == "Beta Sign-in (done)", _dlabel)
        owned_rows = [row for row in r["streams"] if row["state"] == "owned"]
        touched = [row["touched_at"] for row in owned_rows]
        check("owned rows are stalest-first", touched == sorted(touched),
              str(touched[:4]))
        check("the parked count travels whether or not anything is parked",
              "parked" in r, str(r.keys()))

        print("show — the record plus how long nobody has been near it")
        s._work_stream_verb({"sub": "touch", "name": "Thing 3"})
        r = s._work_stream_verb({"sub": "show", "name": "Thing 3"})
        check("ok", r.get("ok") is True, str(r))
        check("carries the done-when slot", "done_when" in r, str(r.keys()))
        check("carries an untouched age", bool(r.get("untouched_for")), str(r))
        check("no lanes with no pool", r.get("lanes") == 0, str(r.get("lanes")))
        r = s._work_stream_verb({"sub": "show", "name": "nope-not-real"})
        check("an unknown name refuses rather than guessing",
              r.get("ok") is False, str(r))

        print("a register change reaches the streams slice, and the marker agrees")

        class _Slice:
            def __init__(self):
                self.data: dict = {}
                self.kinds: list[str] = []

            def update(self, fn, kind="", payload=None):
                fn(self.data)
                self.kinds.append(kind)

        s._state_projects, s._state_streams = _Slice(), _Slice()
        # wired the way boot wires it: the writer's post-commit hook, which
        # sees the verb's `streams/` commit and nothing else
        w._post_commit.append(s._projects_post_commit)

        def pane_names(state: str) -> list[str]:
            return sorted(r["name"] for r in s._state_streams.data.get("streams", [])
                          if r["state"] == state)

        def marker_fields() -> tuple[list[str], int]:
            out = work.owned_marker()
            owned_part, _, parked_part = out.partition("; parked: ")
            names = [c.rsplit(" (", 1)[0] for c in owned_part.removeprefix("owned: ").split(", ")
                     if c and c != "none" and not c.startswith("+")]
            return sorted(names), int(parked_part or 0)

        def agree(label: str) -> None:
            reg = streams_mod.all()
            owned = sorted(x.name for x in reg if x.state == streams_mod.OWNED)
            parked = sum(1 for x in reg if x.state == streams_mod.PARKED)
            names, n_parked = marker_fields()
            check(f"{label}: the marker's owned: names the register's owned streams",
                  names == owned or (len(owned) > len(names) and set(names) <= set(owned)),
                  f"{names} vs {owned}")
            check(f"{label}: the marker's parked: is the register's parked count",
                  n_parked == parked, f"{n_parked} vs {parked}")
            check(f"{label}: the pane's slice lists the same owned set and parked count",
                  pane_names("owned") == owned and len(pane_names("parked")) == parked,
                  f"{pane_names('owned')} / {pane_names('parked')}")

        work.owned_marker()          # prime the marker cache: a stale one must not survive a verb
        r = s._work_stream_verb({"sub": "own", "name": "Live Pane Check"})
        check("own acks", r.get("ok") is True, str(r))
        check("own publishes a streams update without anything else moving",
              "streams_changed" in s._state_streams.kinds, str(s._state_streams.kinds))
        agree("after own")

        s._work_stream_verb({"sub": "park", "name": "Live Pane Check"})
        check("park moves it from owned to parked in the pushed slice",
              "Live Pane Check" in pane_names("parked")
              and "Live Pane Check" not in pane_names("owned"))
        agree("after park")

        before = len(s._state_streams.kinds)
        s._work_stream_verb({"sub": "touch", "name": "Live Pane Check"})
        check("touch republishes (touched_at is part of the row)",
              len(s._state_streams.kinds) > before)
        agree("after touch")

        s._work_stream_verb({"sub": "done", "name": "Live Pane Check"})
        check("done drops it from both owned and parked in the slice",
              "Live Pane Check" not in pane_names("owned") + pane_names("parked"))
        agree("after done")

    print()
    if FAILED:
        print(f"\033[31m{FAILED} check(s) failed\033[0m")
        return 1
    print("\033[32mall checks passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(main())
