#!/usr/bin/env python3
"""The AEC helper in a shipped bundle (updates-and-distribution §5.4).

This is the design's #1 flagged risk, and the reason is worth restating
where the test lives: `CFG.SPEAKER_MODE` defaults **true**, so the helper
is the DEFAULT audio path, not an opt-in. Every one of the three things
the source-tree path does is fatal in a notarised app —

- an end-user Mac has no `swiftc`, so the compile raises and the default
  path dies on first run;
- writing the binary into the bundle breaks its code-signature seal (and
  `/Applications` is not writable by a non-admin user anyway);
- an ad-hoc `codesign --sign -` is a notarisation rejection outright.

So the claim under test is absolute, and since T2.6 it is absolute
*everywhere* rather than only inside a bundle: **`ensure_helper` never
shells out** — not when the helper is there, not when it is missing, and
not when it is stale. A missing helper in a shipped build is a stated
failure and a broken release; in a source checkout it is a stated failure
naming `scripts/build_helper.py`. The one thing it must never be is a
compile attempt.

The second half is the identifier (§5.4, task 4.2): `dev.vori.aec-io`,
under the same root as the app, and the same string in Python and in the
plist that is actually bound into the binary — the plist is what TCC
reads, so a disagreement means the grant keys to something other than
what the code thinks.

    python scripts/test_aec_packaged.py
"""

from __future__ import annotations

import os
import pathlib
import plistlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.platform.darwin import audio as aec  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


class Tripwire:
    """Stands in for `subprocess.run`. Any call at all is the failure."""

    def __init__(self) -> None:
        self.calls: list[list] = []

    def __call__(self, argv, *a, **kw):
        self.calls.append(list(argv))
        raise AssertionError(f"shelled out to {argv!r}")

    @property
    def tools(self) -> list[str]:
        return [c[0] for c in self.calls]


def main() -> int:
    print("\n\033[1mthe AEC helper in a shipped bundle (§5.4)\033[0m\n")

    # ── finding the bundle ────────────────────────────────────────────
    inside = ("/Applications/vori.app/Contents/Resources/runtime/lib/"
              "python3.12/site-packages/vori/platform/darwin/audio.py")
    check(aec.bundle_root(inside) == "/Applications/vori.app/Contents",
          "a module under vori.app/Contents finds the bundle root")
    check(aec.bundle_root("/Users/x/code/ginu/vori/platform/darwin/audio.py")
          is None,
          "a source checkout finds none — no bundle, no packaged branch")
    check(aec.bundle_root("/Users/x/Contents/vori/audio.py") is None,
          "a directory merely called Contents is not a bundle: the .app "
          "parent is the test, not the name")

    real = aec.subprocess.run
    tripwire = Tripwire()
    aec.subprocess.run = tripwire
    real_bundled = aec.bundled_helper
    try:
        with tempfile.TemporaryDirectory() as td:
            macos = pathlib.Path(td) / "vori.app" / "Contents" / "MacOS"
            macos.mkdir(parents=True)
            helper = macos / "aec_io"

            aec.bundled_helper = lambda: str(helper)

            check(real_bundled.__doc__ is not None
                  and "MacOS" in real_bundled.__doc__,
                  "the packaged path is Contents/MacOS/aec_io")

            # ── the helper is there ───────────────────────────────────
            helper.write_bytes(b"#!/bin/sh\nexit 0\n")
            os.chmod(helper, 0o755)
            check(aec.ensure_helper() == str(helper),
                  "a packaged build returns the helper from inside the bundle")
            check(not tripwire.calls,
                  "…having shelled out to nothing at all")

            # ── the helper is missing ────────────────────────────────
            helper.unlink()
            raised = ""
            try:
                # The DEFAULT call, build_if_missing=True — the packaged
                # branch must win over the flag, because the flag is what a
                # caller in a shipped app would get wrong.
                aec.ensure_helper()
            except aec.AECUnavailable as e:
                raised = str(e)
            except AssertionError as e:   # the tripwire fired
                raised = f"COMPILED: {e}"
            check(raised.startswith("the audio helper is missing"),
                  f"a missing helper is a stated failure ({raised[:60]!r})")
            check("cannot be compiled here" in raised,
                  "…that says why, rather than leaving a reader to guess")
            check(not tripwire.calls,
                  "…and STILL nothing was shelled out to — not swiftc, not "
                  "codesign")

        # ── the source tree: no helper, and a stale one ───────────────
        # T2.6 took the compiling branch out entirely, so the source tree
        # is held to the same absolute claim the bundle is: it refuses,
        # and it names the build step. There is no flag to pass any more —
        # `build_if_missing` existed only to gate the compile.
        aec.bundled_helper = lambda: None
        real_bin, real_src = aec.HELPER_BIN, aec.HELPER_SRC
        try:
            aec.HELPER_BIN = "/nonexistent/aec_io"
            raised = ""
            try:
                aec.ensure_helper()
            except aec.AECUnavailable as e:
                raised = str(e)
            except AssertionError as e:
                raised = f"COMPILED: {e}"
            check("not built" in raised,
                  f"a source checkout with no helper refuses rather than "
                  f"compiling ({raised[:40]!r})")
            check("scripts/build_helper.py" in raised,
                  "…naming the build step, so the remedy is in the refusal "
                  "rather than in somebody's head")
            check(not tripwire.calls, "…with no subprocess either")

            # A binary older than its source is refused too. The Swift side
            # and the Python side share a wire protocol — T2.4 added a
            # fourth tag to both at once — and a stale helper may speak a
            # different one. A protocol mismatch is a silent wrong answer.
            with tempfile.TemporaryDirectory() as td:
                stale = pathlib.Path(td) / "aec_io"
                stale.write_bytes(b"\xcf\xfa\xed\xfe")
                newer = pathlib.Path(td) / "aec_io.swift"
                newer.write_text("// newer than the binary\n")
                os.utime(stale, (1_700_000_000, 1_700_000_000))
                os.utime(newer, (1_800_000_000, 1_800_000_000))
                aec.HELPER_BIN, aec.HELPER_SRC = str(stale), str(newer)
                raised = ""
                try:
                    aec.ensure_helper()
                except aec.AECUnavailable as e:
                    raised = str(e)
                except AssertionError as e:
                    raised = f"COMPILED: {e}"
                check("older than" in raised,
                      f"a helper older than its source refuses rather than "
                      f"being used ({raised[:40]!r})")
                check(not tripwire.calls,
                      "…and STILL nothing compiled — a stale helper is a "
                      "stated failure, not a rebuild trigger")
        finally:
            aec.HELPER_BIN, aec.HELPER_SRC = real_bin, real_src
    finally:
        aec.subprocess.run = real
        aec.bundled_helper = real_bundled

    # ── the identifier (task 4.2) ─────────────────────────────────────
    check(aec.HELPER_ID == "dev.vori.aec-io",
          f"HELPER_ID is dev.vori.aec-io (got {aec.HELPER_ID!r})")
    plist = pathlib.Path(aec.HELPER_PLIST)
    with open(plist, "rb") as f:
        data = plistlib.load(f)
    check(data.get("CFBundleIdentifier") == aec.HELPER_ID,
          "…and native/Info.plist agrees — the plist is what TCC reads, so "
          "a disagreement keys the grant to something the code does not know")
    check(data.get("NSMicrophoneUsageDescription"),
          "…and the usage description is still there: without it the "
          "request is denied with no prompt at all")

    # ── no personal reverse-DNS left anywhere it ships ────────────────
    root = pathlib.Path(__file__).resolve().parent.parent
    hits = []
    for path in list(root.glob("vori/**/*.py")) + [plist] + \
            list((root / "vori-desktop/src-tauri").rglob("*.rs")) + \
            [root / "vori-desktop/src-tauri/tauri.conf.json"]:
        try:
            text = path.read_text(errors="ignore")
        except OSError:
            continue
        for line in text.splitlines():
            if "com.robin" in line and "LEGACY_" not in line \
                    and not line.lstrip().startswith("#"):
                hits.append(f"{path.name}: {line.strip()[:60]}")
    check(not hits,
          f"no personal reverse-DNS identifier ships in the app{hits and ' — ' + '; '.join(hits) or ''}")

    n = 17
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
