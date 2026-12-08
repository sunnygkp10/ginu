#!/usr/bin/env python3
"""The product API host lives in exactly one place (config.CFG.API_BASE_URL).

The user's rule: promoting from the beta host to the apex is a one-line change.
That is only true while nothing else spells the host out, so this file holds
three claims:

  §1  Unset, the base is the beta host — not the apex, and not the relay.
      `remote.vori.dev` has its own env var (REMOTE_URL) and is a different
      host: a relay move must never look like a product-API move, so §2
      checks the relay does NOT follow this variable.

  §2  Every derived value follows an override, and follows it exactly. The
      three constants are computed at import time, so this is proved in a
      subprocess — setting the variable after `import vori.feedback` would
      prove nothing about the code that actually builds the URL.

  §3  Nothing still hardcodes the old literal. A grep, because the point of
      the change is that the string is gone, and a derived value that is
      right today can still be spelled out in a fifth module tomorrow.

The release manifest is deliberately NOT one of the derived values here
anymore — `updates/check.py`'s MANIFEST_URL follows its own host,
`CFG.RELEASES_BASE_URL`, pinned by `scripts/test_releases_base_url.py`. See
that file for why: the installer's home is fixed at the apex forever and
must not move when this one does.

Run:  python scripts/test_api_base_url.py
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from vori import brand  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
PKG = ROOT / "vori"

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


#: Reads the three derived values out of a fresh interpreter. JSON on the
#: last line so an import-time warning on stderr cannot corrupt the parse.
PROBE = """
import json
import vori.config as config
import vori.feedback as feedback
import vori.statistics_sender as statistics_sender
import vori.verify as verify

print(json.dumps({
    "base": config.CFG.API_BASE_URL,
    "remote": config.CFG.REMOTE_URL,
    "remote_public": config.CFG.REMOTE_PUBLIC_URL,
    "feedback": feedback._FEEDBACK_URL,
    "stats": statistics_sender.ENDPOINT,
    "ua": verify._UA,
}))
"""


def probe(base: str | None) -> dict:
    """Import everything with the variable set, or explicitly absent."""
    env = dict(os.environ)
    env.pop("VORI_API_BASE_URL", None)
    env.pop("VORI_WORKER", None)
    if base is not None:
        env["VORI_API_BASE_URL"] = base
    # Same posture as the offline runner: never let an import resolve a real
    # durable path. Nothing here boots a session, but `vori/config.py` reads
    # paths at construction.
    with tempfile.TemporaryDirectory(prefix="vori-apibase-") as home:
        env["VORI_HOME"] = home
        proc = subprocess.run(
            [sys.executable, "-c", PROBE],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
    if proc.returncode != 0:
        raise SystemExit(f"probe failed:\n{proc.stdout}\n{proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def derived(got: dict) -> dict:
    base = got["base"]
    return {
        "feedback": f"{base}/api/feedback",
        "stats": f"{base}/api/stats",
        "ua": f"vori-artifact-check/1 (+{base})",
    }


def defaults() -> None:
    got = probe(None)
    check(got["base"] == brand.SITE_ORIGIN,
          "unset, the base is the brand's site origin")
    for name, want in derived(got).items():
        check(got[name] == want, f"{name} derives from the base ({got[name]})")
    check(got["remote"] == brand.RELAY_ORIGIN,
          f"the relay host is the brand's ({brand.RELAY_ORIGIN})")
    check(got["remote_public"] == brand.RELAY_ORIGIN,
          f"the public relay host is the brand's ({brand.RELAY_ORIGIN})")


def follows_the_override() -> None:
    apex = "https://apex.example"
    got = probe(apex)
    check(got["base"] == apex, "VORI_API_BASE_URL sets the base")
    for name, want in derived(got).items():
        check(got[name] == want, f"{name} follows the override ({got[name]})")
    # The whole reason the relay is not folded in: moving one is not moving
    # the other, and a promotion that silently repointed the phone would be
    # undetectable until it failed on real hardware.
    check(got["remote"] == brand.RELAY_ORIGIN,
          "the relay does NOT follow the API override")
    check(got["remote_public"] == brand.RELAY_ORIGIN,
          "the public relay does NOT follow the API override")


def one_place() -> None:
    """`vori/brand.py` is the only file that may spell a host out.

    API_BASE_URL and RELEASES_BASE_URL default from it (the site origin);
    config.py carries no host literal of its own, and neither does anything
    else under vori/."""
    pattern = re.compile(r"vori\.dev|ginu\.ai")
    definition = PKG / "brand.py"
    offenders = [
        f"{path.relative_to(ROOT)}:{i}: {line.strip()}"
        for path in sorted(PKG.rglob("*.py"))
        if path != definition
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if pattern.search(line) and not line.lstrip().startswith("#")
    ]
    check(not offenders,
          "no host literal outside vori/brand.py"
          + ("" if not offenders else "\n      " + "\n      ".join(offenders)))
    cfg = (PKG / "config.py").read_text(encoding="utf-8")
    check("_brand.SITE_ORIGIN" in cfg and "_brand.RELEASES_BASE_URL" in cfg,
          "config.py defaults API_BASE_URL and RELEASES_BASE_URL from brand.py")


def main() -> int:
    print("the canonical API base URL")
    defaults()
    follows_the_override()
    one_place()
    if FAILS:
        print(f"\n{len(FAILS)} failed:")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("\nall good")
    return 0


if __name__ == "__main__":
    sys.exit(main())
