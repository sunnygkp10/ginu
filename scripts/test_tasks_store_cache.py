#!/usr/bin/env python3
"""TaskStore.all() is cached by file stat (ginucpu fix 1).

The 2-second attention tick called `all()` and re-parsed every record on
disk (~510 files, 8 MB). Proven here:

  1. A second `all()` with nothing changed parses zero files.
  2. A record rewritten through `save()` is parsed again and the change is
     visible — the cache never serves a stale record after a write.
  3. A record rewritten by ANOTHER store instance / a raw atomic write (the
     janitor, a hand edit) is seen too, because the key is the file's stat,
     not a hook on our own writers.
  4. A deleted file disappears; a corrupt file is skipped, the rest return.
  5. Callers get copies: mutating a returned record, without saving it,
     does not leak into the next `all()`.

Run:  .venv/bin/python scripts/test_tasks_store_cache.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import tasks  # noqa: E402

_real_load = json.load
_loads = [0]


def _counting_load(*a, **k):
    _loads[0] += 1
    return _real_load(*a, **k)


json.load = _counting_load


def _mk(label, **kw):
    return tasks.TaskRecord(label=label, title=label, prompt="p", **kw)


def main() -> None:
    with tempfile.TemporaryDirectory() as d:
        store = tasks.TaskStore(d)
        for i in range(300):
            store.save(_mk(f"t{i:03d}"))
        first = store.all()
        assert len(first) == 300, len(first)

        _loads[0] = 0
        again = store.all()
        assert len(again) == 300
        assert _loads[0] == 0, f"unchanged store re-parsed {_loads[0]} files"

        # 2. save() then all(): fresh, and only the one file re-parsed.
        rec = store.load("t007")
        rec.title = "renamed"
        store.save(rec)
        _loads[0] = 0
        got = {r.label: r for r in store.all()}
        assert got["t007"].title == "renamed", "stale record after save()"
        assert _loads[0] <= 1, _loads[0]

        # 3. A different instance writes the same dir.
        other = tasks.TaskStore(d)
        r2 = other.load("t008")
        r2.title = "from-elsewhere"
        other.save(r2)
        got = {r.label: r for r in store.all()}
        assert got["t008"].title == "from-elsewhere", "stale after foreign write"
        # raw rewrite with identical size
        p = store._path("t009")
        data = _real_load(open(p))
        data["title"] = "X" * len(data["title"])
        with open(p + ".tmp", "w") as f:
            json.dump(data, f)
        os.replace(p + ".tmp", p)
        got = {r.label: r for r in store.all()}
        assert got["t009"].title == "X" * len("t009"), "stale after raw rewrite"

        # 4. delete + corrupt
        os.unlink(store._path("t010"))
        with open(store._path("t011"), "w") as f:
            f.write("{not json")
        labels = {r.label for r in store.all()}
        assert "t010" not in labels and "t011" not in labels
        assert len(labels) == 298, len(labels)

        # 5. copies
        a = store.all()
        for r in a:
            r.title = "MUTATED"
            r.question_options.append("junk")
        b = store.all()
        assert all(r.title != "MUTATED" for r in b), "cache leaked a caller mutation"
        assert all("junk" not in r.question_options for r in b)
    print("ok")


main()
