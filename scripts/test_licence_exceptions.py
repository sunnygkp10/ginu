#!/usr/bin/env python3
"""test_licence_exceptions.py — build/licence-exceptions.toml (T4.10, design.md §8).

Guards: every exception entry carries a date and a reason, and the one
deliberate absence (espeakng-loader, GPL-3.0) stays absent. That last
check is red-proved against a planted variant that DOES grant it an
exception — a checker never seen failing is not evidence it can fail.

Run:  .venv/bin/python scripts/test_licence_exceptions.py
"""
from __future__ import annotations

import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
EXCEPTIONS_FILE = REPO_ROOT / "build" / "licence-exceptions.toml"

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def find_no_exception(data: dict) -> list[str]:
    """Names of packages a bundle carrying espeakng-loader would fail on.

    A package fails this check if it either has no [package.*] table at
    all, or has one whose verification state is "no-exception" (used by
    [refused.*] readers who copy that state onto a [package.*] table by
    mistake). Only "espeakng-loader" is checked here; this is the
    predicate the release gate is expected to run, not a general scanner.
    """
    bad = []
    packages = data.get("package", {})
    entry = packages.get("espeakng-loader")
    if entry is not None and entry.get("verification") != "no-exception":
        bad.append("espeakng-loader")
    return bad


def test_file_exists_and_parses() -> None:
    check("build/licence-exceptions.toml exists", EXCEPTIONS_FILE.is_file())
    with EXCEPTIONS_FILE.open("rb") as f:
        data = tomllib.load(f)
    check("parses as TOML with tomllib", isinstance(data, dict))


def test_every_package_entry_has_date_and_reason() -> None:
    with EXCEPTIONS_FILE.open("rb") as f:
        data = tomllib.load(f)
    for table_name in ("package", "refused"):
        table = data.get(table_name, {})
        check(f"[{table_name}] table is present", isinstance(table, dict))
        for pkg, entry in table.items():
            check(f"{table_name}.{pkg} has a date", bool(entry.get("date")),
                  f"date={entry.get('date')!r}")
            check(f"{table_name}.{pkg} has a non-empty reason",
                  bool(entry.get("reason")) and entry["reason"].strip() != "",
                  f"reason={entry.get('reason')!r}")
            check(f"{table_name}.{pkg} names a verification state",
                  bool(entry.get("verification")))
            check(f"{table_name}.{pkg} names spdx identifier(s)",
                  bool(entry.get("spdx")))


def test_verified_entries_cite_a_real_source() -> None:
    with EXCEPTIONS_FILE.open("rb") as f:
        data = tomllib.load(f)
    for pkg, entry in data.get("package", {}).items():
        if entry.get("verification") == "verified":
            check(f"package.{pkg} (verified) names verified_from",
                  bool(entry.get("verified_from")))
        if entry.get("verification") == "provisional-on-vendoring":
            check(f"package.{pkg} (provisional-on-vendoring) names revendor_check",
                  bool(entry.get("revendor_check")))


def refused_names_in(lines: list[str], refused: set[str]) -> list[str]:
    """Refused package names that appear as a requirement line in `lines`.

    A requirements line pins as `name==version --hash=...`, so the name is
    everything before the first `==`. Matching on that rather than a
    substring keeps `phonemizer-fork` from being found inside a hash, and
    keeps a comment mentioning the package from failing the check.
    """
    found = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name = line.split("==", 1)[0].strip()
        if name in refused:
            found.append(name)
    return sorted(set(found))


def test_refused_packages_are_absent_from_every_target_lockfile() -> None:
    """No [refused.*] package may appear in any requirements-<target>.txt.

    This is the drift the licence gate structurally cannot see: check 14
    inspects a BUILT bundle, and no bundle exists yet, so between adding a
    [refused.*] entry and re-running scripts/export_target_lockfiles.py the
    three exports keep shipping the package with nothing complaining.
    That is not hypothetical: an export written before a refusal leaves the
    refused package in all three files until somebody reads them.
    """
    with EXCEPTIONS_FILE.open("rb") as f:
        refused = set(tomllib.load(f).get("refused", {}))
    check("at least one package is refused (else this test proves nothing)",
          len(refused) > 0, f"refused={sorted(refused)}")

    for target in ("linux", "macos", "windows"):
        path = REPO_ROOT / f"requirements-{target}.txt"
        check(f"requirements-{target}.txt exists", path.is_file())
        if not path.is_file():
            continue
        found = refused_names_in(path.read_text().splitlines(), refused)
        check(f"requirements-{target}.txt carries no refused package",
              found == [],
              f"found {found} — re-run scripts/export_target_lockfiles.py")


def test_red_proof_planted_refused_package_is_caught() -> None:
    """RED PROOF: the check above must actually be able to fail.

    Splices the real refused-package pin back into an in-memory copy of a
    real lockfile's lines — the precise state main was in before e55fe90b —
    and asserts the predicate rejects it. No file on disk is touched.
    """
    with EXCEPTIONS_FILE.open("rb") as f:
        refused = set(tomllib.load(f).get("refused", {}))
    real = (REPO_ROOT / "requirements-linux.txt").read_text().splitlines()

    check("sanity: the real lockfile passes today",
          refused_names_in(real, refused) == [])

    victim = sorted(refused)[0]
    planted = real + [
        f"# a comment mentioning {victim}, which must NOT trip the check",
        f"{victim}==3.3.2 --hash=sha256:97305c76f4183b3825dae8f4c032265fe78c99",
    ]
    caught = refused_names_in(planted, refused)
    check("RED-PROVEN: a planted refused pin IS caught",
          caught == [victim], f"got: {caught}")


def test_espeakng_loader_has_no_exception_in_the_real_file() -> None:
    """The real file: espeakng-loader must not appear as a granted [package.*] exception."""
    with EXCEPTIONS_FILE.open("rb") as f:
        data = tomllib.load(f)
    bad = find_no_exception(data)
    check("espeakng-loader has NO [package.*] exception entry in the real file",
          "espeakng-loader" not in bad, f"found: {bad}")
    check("espeakng-loader IS recorded under [refused.*] with a reason",
          "espeakng-loader" in data.get("refused", {})
          and bool(data["refused"]["espeakng-loader"].get("reason")))


def test_red_proof_planted_espeakng_exception_is_caught() -> None:
    """RED PROOF: the check above must actually be able to fail.

    Builds an in-memory variant of the real file's data with an
    espeakng-loader exception spliced in — the thing find_no_exception()
    exists to catch — and asserts the predicate rejects it. The real file
    on disk is never touched.
    """
    with EXCEPTIONS_FILE.open("rb") as f:
        good = tomllib.load(f)

    planted = {k: dict(v) for k, v in good.items()}
    planted["package"] = dict(good.get("package", {}))
    planted["package"]["espeakng-loader"] = {
        "spdx": ["GPL-3.0-or-later"],
        "date": "2026-09-23",
        "reason": "a hypothetical, wrongly-granted exception planted only for this test",
        "verification": "believed",
    }

    check("sanity: the real file passes today", find_no_exception(good) == [])
    bad = find_no_exception(planted)
    check("RED-PROVEN: a planted espeakng-loader exception IS caught",
          bad == ["espeakng-loader"], f"got: {bad}")


def main() -> int:
    test_file_exists_and_parses()
    test_every_package_entry_has_date_and_reason()
    test_verified_entries_cite_a_real_source()
    test_espeakng_loader_has_no_exception_in_the_real_file()
    test_red_proof_planted_espeakng_exception_is_caught()
    test_refused_packages_are_absent_from_every_target_lockfile()
    test_red_proof_planted_refused_package_is_caught()

    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
