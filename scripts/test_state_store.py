"""state/2 — the store: slices, versions, single writer.

    python scripts/test_state_store.py
"""

from __future__ import annotations

import pathlib
import sys
import threading

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.state.store import SingleWriterViolation, Store  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1mthe store (state/2)\033[0m\n")

    st = Store(strict=True)
    tok = st.register("session", {"mode": "normal"})
    check(st.version("session") == 0, "a fresh slice is at version 0")

    v = st.mutate("session", tok, lambda d: d.update(mode="walking"))
    check(v == 1, "a mutate bumps the version exactly once")
    data, ver = st.snapshot("session")
    check(data == {"mode": "walking"} and ver == 1, "snapshot returns data + version")

    # snapshots are copies — mutating one never touches live state
    data["mode"] = "corrupted"
    check(st.snapshot("session")[0]["mode"] == "walking",
          "a mutated snapshot never leaks back into the store")

    # single writer, enforced
    try:
        st.mutate("session", object(), lambda d: d.clear())
        check(False, "a wrong writer raises in strict mode")
    except SingleWriterViolation:
        check(True, "a wrong writer raises in strict mode")

    complaints: list[str] = []
    lax = Store(strict=False, complain=complaints.append)
    t2 = lax.register("agents")
    lax.mutate("agents", t2, lambda d: d.update(n=1))
    v_before = lax.version("agents")
    lax.mutate("agents", object(), lambda d: d.update(n=999))
    check(lax.version("agents") == v_before and lax.snapshot("agents")[0]["n"] == 1,
          "in production mode the bad write is dropped, not applied")
    check(len(complaints) == 1, "…and complained about exactly once")

    # root reflects every slice
    st.register("attention")
    check(st.root() == {"session": 1, "attention": 0},
          "root lists every slice with its version")

    # concurrent mutations serialize; count is exact
    tok3 = st.register("counter", {"n": 0})
    def bump() -> None:
        for _ in range(200):
            st.mutate("counter", tok3, lambda d: d.update(n=d["n"] + 1))
    ts = [threading.Thread(target=bump) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    data, ver = st.snapshot("counter")
    check(data["n"] == 1600 and ver == 1600,
          "1600 concurrent mutates land exactly, versions in lockstep")

    try:
        st.register("session")
        check(False, "double registration refused")
    except ValueError:
        check(True, "double registration refused")

    n = 10
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
