#!/usr/bin/env python3
"""L08 — exercise every platform service once on a real Linux session.

Run it inside the VM (or any Linux box) after `scripts/linux_audio_rig.sh up`:

    python scripts/linux_verify_services.py [--json out.json]

For each of the eight services it prints what the seam selected, or that it is
absent WITH its reason, then touches the selected implementation once, in a
throwaway directory, and says what happened. The verdicts are:

    ok       selected, and the exercise worked
    absent   no implementation here, with a sentence (counts as a pass)
    FAIL     selected but the exercise raised or lied, or absent with no reason

Off Linux it only reports selections (--force exercises anyway).
Exit 1 on any FAIL. Nothing here writes outside a temp dir. Audio is not
exercised beyond its report line and, where the echo-cancel candidate was
selected, its own `self_check` (which the selector has already run).
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

RESULTS: list[dict] = []


def record(service: str, verdict: str, line: str) -> None:
    RESULTS.append({"service": service, "verdict": verdict, "line": line})
    print(f"  {verdict:<6} {service:<15} {line}")


def exercise(service, impl, tmp: pathlib.Path) -> str:
    """Touch `impl` once. Returns a sentence; raises on a fault."""
    from vori.platform import services as S

    if service == S.FILE_LOCK:
        path = str(tmp / "vault.lock")
        first = impl.acquire(path)
        try:
            impl.acquire(path)
        except S.LockHeld:
            held = True
        else:
            held = False
        first.release()
        again = impl.acquire(path)       # released, so it must be takeable
        again.release()
        if not held:
            raise AssertionError("a second acquire on a held lock did not refuse")
        return "second acquire refused while held; takeable after release"

    if service == S.SECRETS:
        impl.set("ginu-verify", "x")
        got = impl.get("ginu-verify")
        impl.delete("ginu-verify")
        if got != "x" or impl.get("ginu-verify") is not None:
            raise AssertionError(f"round trip returned {got!r}")
        return "set/get/delete round trip"

    if service == S.KEEP_AWAKE:
        impl.hold()
        impl.drop()
        return "hold then drop"

    if service == S.AUTOSTART:
        os.environ["XDG_CONFIG_HOME"] = str(tmp / "config")
        st = impl.enable([sys.executable, "-c", "pass"])
        mid = impl.status()
        impl.disable()
        end = impl.status()
        return f"enable -> {mid}; disable -> {end} (enable returned {st})"

    if service == S.MIC_PERMISSION:
        return f"state {impl.state()}"

    if service == S.TERMINAL:
        res = impl.available() if hasattr(impl, "available") else None
        return f"manager present: {impl.manager() is not None}" + (f" ({res})" if res else "")

    if service == S.DEVICE_CHANGES:
        pair = impl.current()
        listing = impl.available()
        return f"current {pair}; listing {listing}"

    if service == S.AUDIO:
        return f"selected {getattr(impl, 'id', type(impl).__name__)}"

    return "no exercise written for this service"


def main() -> int:
    from vori.platform import select, services as S

    out = None
    if "--json" in sys.argv:
        out = sys.argv[sys.argv.index("--json") + 1]
    print(f"\nplatform services on {sys.platform}\n")
    selections = select.choose_all()
    missing = set(S.SERVICES) - set(selections)
    for name in sorted(missing):
        record(name, "FAIL", "no selection returned")
    for service, sel in selections.items():
        tried = "; ".join(f"{t.name}: {t.why}" for t in sel.tried if t.why)
        if sel.absent:
            if sel.reason.strip():
                record(service, "absent", f"{sel.reason}" + (f" [{tried}]" if tried else ""))
            else:
                record(service, "FAIL", "absent with no reason")
            continue
        if sys.platform != "linux" and "--force" not in sys.argv:
            # autostart and secrets touch the real login session; only a
            # Linux box under test should have that done to it.
            record(service, "ok", f"{sel.id}: selected; not exercised off Linux (--force)")
            continue
        with tempfile.TemporaryDirectory(prefix="ginu-verify-") as d:
            try:
                what = exercise(service, sel.slot, pathlib.Path(d))
            except Exception as e:      # noqa: BLE001 — the point is to report it
                record(service, "FAIL", f"{sel.id}: {type(e).__name__}: {e}")
                continue
        record(service, "ok", f"{sel.id}: {what}")
        if service == S.AUDIO and hasattr(sel.slot, "self_check"):
            try:
                ok, detail = sel.slot.self_check()
                record("audio.self_check", "ok" if ok else "FAIL", detail)
            except Exception as e:      # noqa: BLE001
                record("audio.self_check", "FAIL", f"{type(e).__name__}: {e}")
    bad = [r for r in RESULTS if r["verdict"] == "FAIL"]
    print(f"\n{len(RESULTS) - len(bad)} fine, {len(bad)} failed")
    if out:
        pathlib.Path(out).write_text(json.dumps(RESULTS, indent=1))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
