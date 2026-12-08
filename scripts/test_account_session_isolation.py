#!/usr/bin/env python3
"""ID-7's isolation property: the voice loop never reads the account session.

The account session is one keychain entry, `ginu/account/session` (design
§2.7, minted by the provider doors and the email door). Exactly two places are
allowed to *spend* it — the feedback sender, which sends it as a bearer token,
and the enrolment client (§11), which spends it on an approval assertion — plus
`vori/account.py`, the sign-in path that mints and deletes it. Nothing on the
conversation path may. ID-7 says sign-in gates nothing in the voice loop, and
backend unavailability is invisible in conversation only because no
turn-taking, ear, mouth or CLI-bridge code can reach the account at all.

§1  The four voice-loop modules — `vori/session.py`, `vori/ears.py`,
    `vori/mouth.py`, `vori/cli_bridge.py` — spell neither the key nor its
    `ginu/account` namespace, in any line.
§2  Those same four hold no handle that can read a keychain value: no import
    of the secrets store's `get`/`set`/`delete`, and no direct `import
    keyring` (storage spec §7: nothing but `vori/storage/secrets.py` calls
    keyring). A module that imports the failure type is not a reader; a
    module that imports the getter is.
§3  Both scanners are sensitive to the real thing: they fire on
    `vori/feedback.py`, the sender that legitimately reads the key. A checker
    never seen to fail is not evidence, so the positive control lives in this
    file rather than in a commit message.
§4  Every module under `vori/` that reads the key is on an explicit
    allow-list, and every entry on that list still reads it. The namespace is
    always spelled as the whole key in one string literal — never assembled
    from fragments.
**This is a test, not a build rule** (design Assumption 25). The TypeScript
side of the wider product is specified to enforce its boundaries with
dependency-cruiser (SP §4.3, another repo's design); nothing in *this* repo
does — no import-linter, grimp or equivalent in `pyproject.toml` or
`uv.lock`, and no dependency-cruiser in the web build's manifests either
(checked). Nothing here fails a build for an import, only for a
failing test, and a test only fails if someone runs it —
`scripts/run_offline_tests.py`, the set every state/* task is expected to keep
green. It also checks *spellings*, not
reachability: a module that assembles the key from pieces shorter than
`ginu/account`, or reads it through a name re-exported from an allow-listed
module, is out of its reach. Nor is the rule transitive — the UI legitimately
reaches the feedback sender, so a transitive rule would refuse the product.
What it does check, it checks exactly.

Run:  python scripts/test_account_session_isolation.py
"""

from __future__ import annotations

import ast
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PKG = ROOT / "vori"

KEY = "ginu/account/session"
NAMESPACE = "ginu/account"

#: The modules ID-7's property names, spelled as paths so a module that is
#: renamed or deleted fails here rather than shrinking the scan to nothing.
VOICE_LOOP = (
    "vori/session.py",
    "vori/ears.py",
    "vori/mouth.py",
    "vori/cli_bridge.py",
)

#: Every module allowed to read the account session (§2.7: "read by exactly
#: two places"). That is what an allow-list is for — an unknown reader
#: refuses loudly rather than passing quietly (the immutable-ids
#: rule, applied to a dependency instead of an id).
#:
#: `vori/account.py` is the third and is not a consumer at all: §2.7 counts
#: the places that *spend* the session (the feedback sender and the enrolment
#: approval), and this is the one that mints it — it must read the entry it
#: wrote to answer `account.status`, and delete it to sign somebody out. It
#: has no caller on the conversation path, which is the property §1 and §2
#: hold.
ALLOWED_READERS = {
    "vori/feedback.py",  # the feedback sender: Authorization: Bearer <session>
    "vori/account.py",   # sign-in, sign-out and deletion for the profile row
    "vori/remote/enrol.py",  # the enrolment client: Authorization: Bearer <session>
}

#: The store's value-reaching surface. Importing `KeychainUnavailable` says a
#: module knows the store can fail; importing these says it reads it.
VALUE_NAMES = {"get", "set", "delete"}
SECRETS_MODULE = "vori.storage.secrets"
SECRETS_PACKAGE = "vori.storage"

FAILS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


def spelling_hits(text: str) -> list[str]:
    """Every line spelling the key or its namespace, as `line: text`."""
    return [
        f"{number}: {line.strip()}"
        for number, line in enumerate(text.splitlines(), 1)
        if NAMESPACE in line
    ]


def resolve(node: ast.ImportFrom, package: tuple[str, ...]) -> str:
    """The dotted module an ImportFrom names, however deep its dots go."""
    if not node.level:
        return node.module or ""
    base = list(package[: len(package) - node.level + 1])
    return ".".join(base + (node.module or "").split("."))


def secret_handles(text: str, package: tuple[str, ...]) -> list[str]:
    """Imported names that can read or write a keychain value."""
    try:
        tree = ast.parse(text)
    except SyntaxError as error:  # pragma: no cover — a broken module is its own red
        return [f"unparseable source: {error}"]
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in ("keyring", SECRETS_MODULE):
                    found.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            target = resolve(node, package)
            if target == SECRETS_MODULE:
                for alias in node.names:
                    if alias.name in VALUE_NAMES or alias.name == "*":
                        found.append(f"{target}.{alias.name}")
            elif target == SECRETS_PACKAGE:
                for alias in node.names:
                    if alias.name == "secrets":
                        found.append(SECRETS_MODULE)
    return found


def check_voice_loop() -> None:
    print("\nthe voice loop cannot reach the account")
    for relative in VOICE_LOOP:
        path = ROOT / relative
        if not path.exists():
            check(False, f"{relative} is missing — the scan cannot cover it")
            continue
        text = path.read_text(encoding="utf-8")
        package = path.relative_to(ROOT).parts[:-1]
        spellings = spelling_hits(text)
        handles = secret_handles(text, package)
        check(
            not spellings and not handles,
            f"{relative} spells neither the key nor its namespace, and holds "
            f"no keychain handle",
            "; ".join([*spellings, *handles]),
        )


def check_scanners_are_sensitive() -> None:
    """§3 — the positive control, on the live source, not on a fixture."""
    print("\nthe scanners fire on the one module that does read it")
    sender_text = (PKG / "feedback.py").read_text(encoding="utf-8")
    hits = spelling_hits(sender_text)
    check(
        any(KEY in hit for hit in hits),
        "the spelling scan finds the key in vori/feedback.py",
        f"hits={hits!r}",
    )
    handles = secret_handles(sender_text, ("vori",))
    check(
        f"{SECRETS_MODULE}.get" in handles,
        "the handle scan finds the secrets store's getter in vori/feedback.py",
        f"handles={handles!r}",
    )


def check_census() -> None:
    print("\nwho reads the key, today")
    readers: dict[str, str] = {}
    for path in sorted(PKG.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if NAMESPACE in text:
            readers[path.relative_to(ROOT).as_posix()] = text
    unknown = sorted(set(readers) - ALLOWED_READERS)
    check(
        not unknown,
        "every .py file in vori/ spelling the namespace is on the allow-list",
        "; ".join(unknown),
    )
    stale = sorted(ALLOWED_READERS - set(readers))
    check(
        not stale,
        "every allow-listed reader still spells it (the list has not gone stale)",
        "; ".join(stale),
    )
    assembled = [
        f"{relative}: {hit}"
        for relative, text in readers.items()
        for hit in spelling_hits(text)
        if f'"{KEY}"' not in hit and f"'{KEY}'" not in hit
    ]
    check(
        not assembled,
        "the namespace is always the whole key as one string literal, never assembled",
        "; ".join(assembled),
    )
    print(f"    readers: {', '.join(sorted(readers)) or '(none)'}")


def main() -> int:
    print("the account session is out of the voice loop (ID-7, design §2.7)")
    check_voice_loop()
    check_scanners_are_sensitive()
    check_census()
    if FAILS:
        print(f"\n{len(FAILS)} failed:")
        for failure in FAILS:
            print(f"  - {failure}")
        return 1
    print("\nall good")
    return 0


if __name__ == "__main__":
    sys.exit(main())
