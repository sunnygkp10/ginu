#!/usr/bin/env python3
"""The weight prefetch's bookkeeping (onboarding 4.1/4.4, T3.2 FR-19, T3.3).

    python scripts/test_weights_prefetch.py

Which rows are wanted, what a warm store reports, what `download-state.json`
says while a run is in flight, and that a cancel stops the run — the same
questions this file has always asked, now asked of `download-state.json`
rather than of the `progress` callback T3.3 deleted. `prefetch()` takes no
callback any more; it is the one writer of the state file, and everything
here reads that file back the way `session.py`'s poller and a fresh process
both would.

The bytes come off a loopback HTTP server (`weights_testkit.py`), which is
cheap enough that "without downloading anything" was not worth preserving
as a stub. The download *mechanics* — resume, corruption, a `Range` the
server ignores — are `test_weights_fetch.py`'s job, not this file's.
"""

from __future__ import annotations

import copy
import os
import pathlib
import sys
import tempfile
import threading

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import weights_testkit as kit  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


def no_manifest(weights, home: pathlib.Path) -> None:
    """A machine with nothing packaged owes nothing — and does not raise.

    `load_manifest` turns an unreadable path into a `ManifestError`, so
    the absent-manifest case has to be answered before the load, not by
    catching `OSError` after it.
    """
    print("\n\033[1mno manifest at all\033[0m\n")
    runtime = home / "runtime" / "manifest.json"
    if runtime.exists():
        runtime.unlink()
    try:
        check(weights.rows() == [], "rows() is empty")
        check(weights.total_bytes(missing_only=True) == 0, "…and nothing is owed")
        weights.prefetch()
        state = weights.read_state()
        check(state == {"files": [], "done_bytes": 0, "total_bytes": 0,
                        "stage": "ready", "error": ""},
              "…and a prefetch writes an empty-run state file rather than "
              "failing", str(state))
    except Exception as e:  # noqa: BLE001
        check(False, "an absent manifest is not an error", repr(e))


def empty_weights(weights, home: pathlib.Path) -> None:
    print("\n\033[1ma manifest with no weights\033[0m\n")
    kit.write_manifest(home, [])
    check(weights.rows() == [], "rows() is empty")
    check(weights.total_bytes(missing_only=True) == 0, "…and nothing is owed")


def _spy_on_write_state(weights, on_write):
    """Patch `weights._write_state` to call `on_write(payload)` before
    writing for real, and return the function that undoes it.

    `payload["files"]` is the same mutable list `prefetch` keeps mutating
    for the rest of the run, so a caller that wants a snapshot rather than
    a moving target must deep-copy what it is handed.
    """
    real = weights._write_state

    def _spy(payload):
        on_write(payload)
        real(payload)

    weights._write_state = _spy
    return lambda: setattr(weights, "_write_state", real)


def cold_then_warm(weights, home: pathlib.Path, base: str, state) -> None:
    print("\n\033[1ma cold store, then a warm one\033[0m\n")
    from vori.storage import paths

    stt = kit.body(200 << 10, 11)
    tts = kit.body(300 << 10, 12)
    state.bodies["/stt.bin"] = stt
    state.bodies["/tts.bin"] = tts
    rows = [kit.weight_row("stt", "stt.bin", stt),
            kit.weight_row("tts", "tts.bin", tts)]
    kit.write_manifest(home, rows)

    got = weights.rows()
    check([(w.role, w.bytes) for w in got]
          == [("stt", len(stt)), ("tts", len(tts))],
          "every manifest weight is one row, role and size",
          str([(w.role, w.bytes) for w in got]))

    total = weights.total_bytes(missing_only=True)
    check(total == len(stt) + len(tts),
          "a cold store owes the whole download", str(total))

    snapshots: list[dict] = []
    undo = _spy_on_write_state(weights, lambda p: snapshots.append(copy.deepcopy(p)))
    try:
        weights.prefetch()
    finally:
        undo()

    dest_stt = paths.models() / "stt" / "fx" / "base" / "stt.bin"
    dest_tts = paths.models() / "tts" / "fx" / "base" / "tts.bin"
    check(dest_stt.is_file() and dest_stt.read_bytes() == stt,
          "the stt weight lands under models/<role>/<backend>/<tier>/")
    check(dest_tts.is_file() and dest_tts.read_bytes() == tts,
          "…and so does the tts one")
    check(not list((paths.models()).rglob("*.part")),
          "…with no .part left behind",
          str([str(p) for p in paths.models().rglob("*.part")]))

    check(snapshots and {s["total_bytes"] for s in snapshots} == {total},
          "the total in the state file never moves during a run",
          str({s["total_bytes"] for s in snapshots}))
    dones = [s["done_bytes"] for s in snapshots]
    check(dones == sorted(dones),
          "done_bytes never goes backwards across files", str(dones))
    check(dones[-1] == total, "…and ends at the total", str(dones[-1]))
    check(max(dones) <= total, "…and never overshoots it", str(max(dones)))
    check(snapshots[-1]["stage"] == "ready",
          "the last snapshot's stage is 'ready'", snapshots[-1]["stage"])

    final = snapshots[-1]
    check({(f["role"], f["state"]) for f in final["files"]}
          == {("stt", "done"), ("tts", "done")},
          "the final state marks both files done", str(final["files"]))
    sample = final["files"][0]
    check(set(sample) == {"role", "backend", "tier", "url", "path",
                          "done_bytes", "total_bytes", "sha256", "state"},
          "each file entry carries exactly the row's shape",
          str(sorted(sample)))

    downloading_roles = [f["role"] for s in snapshots for f in s["files"]
                         if f["state"] == "downloading"]
    check("stt" in downloading_roles,
          "the role reported is the one actually downloading",
          str(downloading_roles[:5]))
    downloading_paths = [f["path"] for s in snapshots for f in s["files"]
                         if f["state"] == "downloading"]
    check(any(downloading_paths), "the file being fetched is named",
          str(downloading_paths[:3]))

    check(weights.total_bytes(missing_only=True) == 0, "a warm store owes nothing")
    check(weights.total_bytes(missing_only=False) == len(stt) + len(tts),
          "…but still knows how big it all is")
    before = len(state.requests)
    weights.prefetch()
    check(len(state.requests) == before,
          "a second prefetch on a warm store downloads nothing",
          f"{len(state.requests) - before} extra request(s)")

    warm_state = weights.read_state()
    check(warm_state is not None and warm_state["stage"] == "ready"
          and warm_state["done_bytes"] == 0 and warm_state["total_bytes"] == 0,
          "…and the state file agrees: nothing owed, nothing done",
          str(warm_state))


def cancel_and_resume(weights, home: pathlib.Path, base: str, state) -> None:
    """A cancelled prefetch keeps its partial, and the next one resumes it."""
    print("\n\033[1ma cancel, and what the next run does with it\033[0m\n")
    from vori.storage import paths

    data = kit.body(600 << 10, 13)
    state.bodies["/vad.bin"] = data
    kit.write_manifest(home, [kit.weight_row("vad", "vad.bin", data)])

    stop = threading.Event()
    triggered = [False]

    def _stop_after_first_chunk(payload):
        if triggered[0]:
            return
        current = next((f for f in payload["files"]
                        if f["state"] == "downloading"), None)
        if current and current["done_bytes"] > 0:
            triggered[0] = True
            stop.set()

    undo = _spy_on_write_state(weights, _stop_after_first_chunk)
    try:
        try:
            weights.prefetch(cancel=stop)
            check(False, "a cancel stops the run")
        except weights.Cancelled:
            check(True, "a cancel stops the run")
        except Exception as e:  # noqa: BLE001
            check(False, "a cancel stops the run", repr(e))
    finally:
        undo()

    dest = paths.models() / "vad" / "fx" / "base" / "vad.bin"
    part = weights._part_path(dest)
    check(not dest.exists(), "…leaving nothing renamed into place")
    partial = part.stat().st_size if part.exists() else -1
    check(0 < partial < len(data), "…and the bytes already down in the .part",
          str(partial))
    check(weights.total_bytes(missing_only=True) == len(data),
          "a half-downloaded weight is still owed in full")

    left = weights.read_state()
    check(left is not None and left["stage"] == "cancelled",
          "the state file records the cancel, not a silent stop", str(left))
    rec = next((f for f in (left or {}).get("files", [])
               if f["role"] == "vad"), None)
    check(rec is not None and rec["state"] == "downloading"
          and rec["done_bytes"] == partial,
          "…and the file's own record matches the .part on disk exactly",
          str(rec))

    before = len(state.for_path("/vad.bin"))
    weights.prefetch()
    after = state.for_path("/vad.bin")
    check(dest.is_file() and dest.read_bytes() == data,
          "the next prefetch finishes the file")
    check(len(after) == before + 1 and after[-1]["range"] == f"bytes={partial}-",
          "…by resuming from the .part, not by starting over",
          str(after[-1]))
    check(not part.exists(), "…and the .part is gone")

    final = weights.read_state()
    check(final is not None and final["stage"] == "ready"
          and final["done_bytes"] == len(data),
          "…and the state file agrees the run finished", str(final))


def kill_then_fresh_process(weights, home: pathlib.Path, base: str, state) -> None:
    """DONE MEANS: a fresh process reads the leftover state file and
    resumes, without re-hashing the file that had already finished."""
    print("\n\033[1ma kill, and a fresh process's resume (T3.3 done "
          "condition)\033[0m\n")
    from vori.storage import paths

    small = kit.body(64 << 10, 21)
    big = kit.body(600 << 10, 22)
    state.bodies["/small.bin"] = small
    state.bodies["/big.bin"] = big
    kit.write_manifest(home, [
        kit.weight_row("stt", "small.bin", small),
        kit.weight_row("tts", "big.bin", big),
    ])

    stop = threading.Event()
    triggered = [False]

    def _stop_once_big_starts(payload):
        if triggered[0]:
            return
        current = next((f for f in payload["files"]
                        if f["role"] == "tts" and f["state"] == "downloading"),
                       None)
        if current and 0 < current["done_bytes"] < len(big):
            triggered[0] = True
            stop.set()

    # Forced to 0 so every chunk writes rather than the usual 4 Hz throttle
    # — otherwise a 600 KB loopback transfer can finish before the next
    # scheduled write, and the kill below would land after the fact
    # instead of mid-file.
    real_interval = weights._STATE_INTERVAL
    weights._STATE_INTERVAL = 0
    undo = _spy_on_write_state(weights, _stop_once_big_starts)
    try:
        try:
            weights.prefetch(cancel=stop)
            check(False, "the run is killed mid-file")
        except weights.Cancelled:
            check(True, "the run is killed mid-file")
    finally:
        undo()
        weights._STATE_INTERVAL = real_interval

    dest_small = paths.models() / "stt" / "fx" / "base" / "small.bin"
    dest_big = paths.models() / "tts" / "fx" / "base" / "big.bin"
    check(dest_small.is_file() and dest_small.read_bytes() == small,
          "the small file finished before the kill")
    check(not dest_big.exists(), "…and the big one did not")

    left = weights.read_state()
    check(left is not None, "a state file survives the kill")
    by_role = {f["role"]: f for f in (left or {}).get("files", [])}
    check(by_role.get("stt", {}).get("state") == "done",
          "…showing the finished file as done", str(by_role.get("stt")))
    tts_rec = by_role.get("tts", {})
    check(tts_rec.get("state") == "downloading"
          and 0 < tts_rec.get("done_bytes", 0) < len(big),
          "…and the killed one mid-flight, not reset to zero",
          str(tts_rec))

    hashed: list = []
    real_hash = weights._sha256_file
    weights._sha256_file = lambda p: hashed.append(p) or real_hash(p)
    try:
        # A fresh process has no state but the manifest and what's on disk
        # — this call is that process, standing in for a new one, since
        # weights.py keeps nothing of its own in memory between calls.
        weights.prefetch()
    finally:
        weights._sha256_file = real_hash

    check(dest_big.is_file() and dest_big.read_bytes() == big,
          "the fresh process finishes the killed file")
    check(len(hashed) == 1,
          "…hashing exactly once — the resumed file's final verify, never "
          "the file that had already finished", str([p.name for p in hashed]))

    final = weights.read_state()
    check(final is not None and final["stage"] == "ready"
          and final["done_bytes"] == final["total_bytes"],
          "…and the state file ends 'ready', matching what's on disk",
          str(final))


def corrupt_state_file_refused(weights) -> None:
    """A corrupt state file is rejected, not half-read."""
    print("\n\033[1ma corrupt state file is rejected, not half-read "
          "(T3.3)\033[0m\n")
    path = weights.state_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    path.write_text("{not valid json", encoding="utf-8")
    check(weights.read_state() is None,
          "truncated/invalid JSON reads as 'nothing to report', not a crash")

    path.write_text('"just a string"', encoding="utf-8")
    check(weights.read_state() is None,
          "valid JSON that is not an object is refused the same way")

    path.unlink()
    check(weights.read_state() is None,
          "an absent file is 'nothing to report' too")


def main() -> int:
    print("\n\033[1mthe weight prefetch (onboarding 4.1, 4.4, T3.3)\033[0m")

    with tempfile.TemporaryDirectory(prefix="vori-weights-prefetch-") as td:
        home = pathlib.Path(td) / "home"
        home.mkdir()
        os.environ["VORI_HOME"] = str(home)
        from vori.inference import weights

        no_manifest(weights, home)
        empty_weights(weights, home)
        with kit.serving({}) as (base, state):
            port = int(base.rsplit(":", 1)[1])
            with kit.loopback_urls(weights, port):
                cold_then_warm(weights, home, base, state)
                cancel_and_resume(weights, home, base, state)
                kill_then_fresh_process(weights, home, base, state)
        corrupt_state_file_refused(weights)

    print()
    if FAILS:
        print(f"\033[31m{len(FAILS)} failed\033[0m")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("\033[32mall green\033[0m")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
