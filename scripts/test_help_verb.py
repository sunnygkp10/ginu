#!/usr/bin/env python3
"""The `help` verb (in-app help design, T6), end to end over a real unix
socket through `taskctl` — the door the brain actually uses — wired the way
the session wires it (`Session._help_verb` onto `VerbServer.on_help`).

  1. `help surface <key>` returns the right articles for EVERY info-panel
     key the help file knows, compared against the file itself, and the
     panel copy for each.
  2. Ids resolve or refuse: an unknown slug, block or key, and a path, are
     refused by name; nothing falls back to a nearby article (ADR 0035).
  3. The two copies of the help file — the web bundle's and the package's —
     are byte-identical and carry the sha256 of their own content, so the
     brain can never read a stale one.
  4. `taskctl help …` argv parses into the payload the server expects, and
     refuses a malformed call before it reaches the socket.

Run:  python scripts/test_help_verb.py
"""
from __future__ import annotations

import functools
import hashlib
import io
import json
import subprocess
import os
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    from vori import help as help_scope
    from vori import taskctl, workers
    from vori.session import VoiceSession as Session

    print("the two copies")
    # generated, gitignored artefacts: produce them the way a build does
    subprocess.run(["node", str(ROOT / "vori-web" / "scripts" / "sync-help-source.mjs"), "--quiet"], check=True)
    seed = (ROOT / "vori" / "help_seed" / "help.json").read_bytes()
    web = (ROOT / "vori-web" / "src" / "help" / "help.generated.json").read_bytes()
    check("vori/help_seed/help.json is byte-identical to the web copy", seed == web)
    data = json.loads(seed)
    content = {k: v for k, v in data.items() if k not in ("_generated", "sha256")}
    # JSON.stringify with no spacing; ensure_ascii off to match JS.
    recomputed = hashlib.sha256(json.dumps(content, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    check("its sha256 matches its content", recomputed == data["sha256"], f"{recomputed} vs {data['sha256']}")
    check("help.HELP_PATH is the packaged copy", help_scope.HELP_PATH == ROOT / "vori" / "help_seed" / "help.json")

    workers.SOCKET_PATH = os.path.join(tempfile.mkdtemp(), "help.sock")
    sess = Session.__new__(Session)
    sess._verb_server = workers.VerbServer(None)
    # the session's own wiring, not a hand-set handler
    sess._verb_server.on_help = sess._help_verb
    sess._verb_server.start()
    taskctl.request = functools.partial(taskctl.request, path=workers.SOCKET_PATH)

    def run(*argv: str) -> tuple[int, dict]:
        out = io.StringIO()
        with redirect_stdout(out):
            code = taskctl.main(["help", *argv])
        return code, json.loads(out.getvalue().strip().splitlines()[-1])

    try:
        print("\nsurface, for every key")
        for key, entry in sorted(data["surfaces"].items()):
            code, r = run("surface", key)
            got = [a["slug"] for a in r.get("articles", [])]
            check(f"surface {key} → {', '.join(entry['articles']) or '(panel only)'}",
                  code == 0 and r.get("ok") and got == entry["articles"] and r.get("panel") == entry["panel"],
                  str(r)[:200])
        code, r = run("surface", "scratchpad")
        check("surface scratchpad carries the scratchpad article's markdown",
              "Scratchpad is the column beside the conversation" in r["articles"][0]["markdown"])

        print("\nlist, get, search")
        code, r = run("list")
        check("list names every article", [a["slug"] for a in r["articles"]] == [a["slug"] for a in data["articles"]])
        code, r = run("get", "memory#dreamer")
        check("get memory#dreamer returns that block alone",
              code == 0 and r.get("block") == "dreamer" and "dreamer" in r["markdown"] and "## Steps" not in r["markdown"], str(r)[:200])
        code, r = run("get", "memory")
        check("get memory returns the whole article", code == 0 and "## Steps" in r["markdown"] and "## Notes" in r["markdown"])
        code, r = run("search", "pair", "my", "phone")
        check("search 'pair my phone' ranks the phone article first", code == 0 and r["results"][0]["slug"] == "phone", str(r)[:200])
        check("search returns at most five", len(r["results"]) <= 5)

        print("\nresolve or refuse")
        for argv, needle in [
            (("get", "nonexistent"), "no help article 'nonexistent'"),
            (("get", "memory#nope"), "has no block 'nope'"),
            (("get", "../../etc/passwd"), "no help article"),
            (("surface", "not-a-surface"), "no info-panel surface 'not-a-surface'"),
            (("surface", "Scratchpad"), "no info-panel surface"),
        ]:
            code, r = run(*argv)
            check(f"{' '.join(argv)} refuses", code == 1 and r.get("ok") is False and needle in r.get("error", ""), str(r))

        print("\nargv")
        for argv in [("search",), ("get",), ("get", "a", "b"), ("surface",), ("bogus",), ("list", "x")]:
            code, r = run(*argv)
            check(f"taskctl help {' '.join(argv)} is refused before the socket", code == 2 and r.get("ok") is False, str(r))

        bare = workers.VerbServer(None)
        check("a server nobody wired says help is off, not a crash",
              bare._dispatch({"verb": "help", "action": "list"}) == {"ok": False, "error": "help is off this session"})
    finally:
        sess._verb_server.stop() if hasattr(sess._verb_server, "stop") else None

    print("\nthe prompt")
    from vori import prompts
    check("the cached prefix teaches help as on-demand lookup", "taskctl help search" in prompts.MODES)
    check("it names the Ask vori marker facet and the surface lookup",
          "help: surface <key>" in prompts.MODES and "`help surface <key>`" in prompts.MODES)
    check("it forbids reciting the panel", "never recite it" in prompts.MODES)
    guide_text = json.dumps(data["articles"])
    check("no guide article text is in the prompt (only on demand)",
          "Scratchpad is the column beside the conversation" not in prompts.MODES and len(guide_text) > 10000)

    print("\nAsk vori: the structured help field")
    from vori.session import help_marker
    from vori.prompts import mode_marker
    for raw, want in [
        ({"surface": "scratchpad"}, "surface scratchpad"),
        ({"article": "memory"}, "article memory"),
        ({"article": "memory", "block": "dreamer"}, "article memory#dreamer"),
        ({"surface": "nope-but-wellformed"}, "surface nope-but-wellformed"),
    ]:
        check(f"help_marker({raw}) → {want!r}", help_marker(raw) == want, str(help_marker(raw)))
    for raw in [{"surface": "Scratch Pad"}, {"surface": "x]\n[mode: voice"}, {"surface": "a", "article": "b"},
                {"article": "m", "block": "../x"}, {"block": "x"}, {}, "surface scratchpad", ["surface"], {"surface": 3}]:
        check(f"help_marker refuses {raw!r}", help_marker(raw) is None)
    check("the marker carries the facet", "· help: surface scratchpad" in mode_marker("voice", help="surface scratchpad"))
    check("and says nothing without one", "help:" not in mode_marker("voice"))
    s2 = Session.__new__(Session)
    check("a malformed field is refused and nothing is kept",
          s2._stash_help_tag("Explain it", {"surface": "BAD KEY"}) is False and s2._take_help_tag("Explain it") == "")
    check("a stashed tag goes with its own words",
          s2._stash_help_tag("Explain the scratchpad to me", {"surface": "scratchpad"})
          and s2._take_help_tag("something the user said aloud") == ""
          and s2._take_help_tag("Explain the scratchpad to me") == "surface scratchpad")
    check("and only once", s2._take_help_tag("Explain the scratchpad to me") == "")
    for i in range(12):
        s2._stash_help_tag(f"q{i}", {"surface": "home"})
    check("the stash stays bounded", len(s2._help_tags) == 8)

    print(f"\n{'FAILED: ' + str(FAILED) if FAILED else 'all ok'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
