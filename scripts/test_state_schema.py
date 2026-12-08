"""state/4 — slice schemas: round-trips, redaction, tolerance.

    python scripts/test_state_schema.py
"""

from __future__ import annotations

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.state import fixtures  # noqa: E402
from vori.state.schema import SLICES, from_json, to_json  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1mslice schemas (state/4)\033[0m\n")

    check(set(fixtures.ALL) == set(SLICES), "every slice has a fixture, no extras")

    for name, make in fixtures.ALL.items():
        obj = make()
        wire = to_json(obj)
        # JSON-serializable end to end
        blob = json.dumps(wire)
        back = from_json(SLICES[name], json.loads(blob))
        redacted = {"pairing", "lease_id"}
        clean = all(getattr(back, f) == getattr(obj, f)
                    for f in wire if f != "schema_version" and f not in redacted)
        check(clean, f"{name}: fixture round-trips through JSON")

    # redaction is mechanical
    sess = to_json(fixtures.session())
    check("pairing" not in sess and "passcode" not in json.dumps(sess)
          and "SECRET" not in json.dumps(sess),
          "session: pairing credentials never serialize")
    rev = to_json(fixtures.review())
    check("lease_id" not in rev and "lease-4f9c2b7d1e" not in json.dumps(rev),
          "review: the lease id never serializes")
    check(rev.get("lease_paths"), "…but the locked paths stay visible")

    # tolerance: unknown keys ignored, missing keys defaulted
    loaded = from_json(SLICES["session"],
                       {"mode": "walking", "some_future_field": 1,
                        "schema_version": 99})
    check(loaded.mode == "walking" and loaded.activity == "listening",
          "unknown keys are ignored, missing keys default")

    n = 5 + len(fixtures.ALL)
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
