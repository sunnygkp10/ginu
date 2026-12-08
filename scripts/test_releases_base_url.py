#!/usr/bin/env python3
"""The installer's one permanent host, decoupled from the product API's.

The app's update check built its manifest URL from
`CFG.API_BASE_URL` (the beta host), the producer (`scripts/release_manifest.py`)
publishes to the apex, and the beta distribution deliberately refuses to
serve `/releases/*` — so the check 404s against the only host it asks, and
does so silently (`scripts/test_updates_silence.py`'s designed non-event).
So decouple: `CFG.RELEASES_BASE_URL` is its own
env-overridable default, fixed at the apex, independent of wherever
`CFG.API_BASE_URL` happens to point. Three claims:

  §1  Unset, `CFG.RELEASES_BASE_URL` IS `release_manifest.PUBLIC_BASE` —
      not just the same literal by coincidence, but the one guarantee this
      file exists to keep true. This is the test that goes red first if the
      app and the publisher ever drift apart again — read it before you
      change either default.

  §2  It is overridable on its own (`VORI_RELEASES_BASE_URL`), for a
      rehearsal or a fixture that needs to point the app at a fake host.

  §3  It does NOT follow `VORI_API_BASE_URL`. A future promotion of the
      product API off beta (`docs/` "API runs on beta, then the apex")
      must never silently move where the installer looks — that reversed
      coupling is the defect this file exists to catch. This is proved in
      a subprocess, because `MANIFEST_URL` is a module-level constant
      computed at import time; setting the variable after `import
      vori.updates.check` would prove nothing about the code that actually
      builds the URL.

Run:  python scripts/test_releases_base_url.py
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import release_manifest  # noqa: E402
from vori import brand  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


#: JSON on the last line so an import-time warning on stderr cannot corrupt
#: the parse.
PROBE = """
import json
import vori.config as config
import vori.updates.check as updates_check

print(json.dumps({
    "releases_base": config.CFG.RELEASES_BASE_URL,
    "api_base": config.CFG.API_BASE_URL,
    "manifest_url": updates_check.MANIFEST_URL,
}))
"""


def probe(*, releases_base: str | None, api_base: str | None) -> dict:
    """Import everything with the variables set, or explicitly absent."""
    env = dict(os.environ)
    env.pop("VORI_RELEASES_BASE_URL", None)
    env.pop("VORI_API_BASE_URL", None)
    env.pop("VORI_WORKER", None)
    if releases_base is not None:
        env["VORI_RELEASES_BASE_URL"] = releases_base
    if api_base is not None:
        env["VORI_API_BASE_URL"] = api_base
    # Same posture as test_api_base_url.py's probe: never let an import
    # resolve a real durable path.
    with tempfile.TemporaryDirectory(prefix="vori-releasesbase-") as home:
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


def matches_the_publisher() -> None:
    got = probe(releases_base=None, api_base=None)
    check(got["releases_base"] == release_manifest.PUBLIC_BASE,
          "unset, CFG.RELEASES_BASE_URL is exactly "
          "release_manifest.PUBLIC_BASE "
          f"({got['releases_base']!r} vs {release_manifest.PUBLIC_BASE!r})")
    check(got["manifest_url"]
          == f"{release_manifest.PUBLIC_BASE}/releases/manifest.json",
          "…so the app's MANIFEST_URL lands on the same host the "
          "release publishes to")
    # Under the Ginu brand the API is reached through the site, so the two
    # defaults are the same origin by design (vori/brand.py). The split
    # still matters through the overrides, pinned below.
    check(got["releases_base"] == brand.RELEASES_BASE_URL
          and got["api_base"] == brand.SITE_ORIGIN,
          "…and both defaults come from vori/brand.py (the site origin)")


def overridable_on_its_own() -> None:
    fake = "https://releases.example"
    got = probe(releases_base=fake, api_base=None)
    check(got["releases_base"] == fake,
          "VORI_RELEASES_BASE_URL sets the releases base")
    check(got["manifest_url"] == f"{fake}/releases/manifest.json",
          "…and MANIFEST_URL follows it")


def does_not_follow_the_api_override() -> None:
    """The one reason the split exists: promoting the API must not move
    the installer's home along with it."""
    apex_promotion = brand.API_ORIGIN
    got = probe(releases_base=None, api_base=apex_promotion)
    check(got["api_base"] == apex_promotion,
          "VORI_API_BASE_URL sets the API base, as before")
    check(got["releases_base"] == release_manifest.PUBLIC_BASE,
          "…but RELEASES_BASE_URL does NOT follow it — still the apex, "
          "unmoved by the API promotion")
    check(got["manifest_url"]
          == f"{release_manifest.PUBLIC_BASE}/releases/manifest.json",
          "…and MANIFEST_URL is unaffected by the API override")

    # The other direction, so a stray host cannot leak into the API side
    # either: pointing the releases base somewhere must not repoint the
    # product API.
    fake = "https://releases.example"
    got = probe(releases_base=fake, api_base=None)
    check(got["api_base"] == brand.SITE_ORIGIN,
          "…and, symmetrically, VORI_RELEASES_BASE_URL does NOT move "
          "the API base")


def main() -> int:
    print("the release manifest's host, decoupled from the API's")
    matches_the_publisher()
    overridable_on_its_own()
    does_not_follow_the_api_override()
    if FAILS:
        print(f"\n{len(FAILS)} failed:")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("\nall good")
    return 0


if __name__ == "__main__":
    sys.exit(main())
