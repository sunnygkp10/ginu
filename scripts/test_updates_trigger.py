#!/usr/bin/env python3
"""The daily update check on the shared clock (§2.4).

Three claims, and the third is the one Assumption 5 exists for:

  - the seeded definition is a daily `schedule` source with `catch_up`,
    locked as one of vori's own, and its `action.call` says what it
    actually does rather than advertising the extension update-check's
    verb;
  - a missed window fires it on the startup pass, which is where "at
    launch" comes from — no second timer and no missed-window logic of
    its own;
  - **nothing on the paint path waits on it.** A callback that sleeps ten
    seconds does not delay the thread that started the engine, because the
    engine holds its own. That is the checkable form of "no more than
    0 ms".

The engine is driven with an injected `list_triggers`, so none of this
needs a real vault or the extensions index.

    python scripts/test_updates_trigger.py
"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def seeded_definition(home: pathlib.Path) -> dict:
    import yaml

    from vori import triggers as engine
    from vori.updates import check as chk

    engine.unregister_system_trigger(chk.SLUG)
    chk.register()

    path = home / "vault" / "extensions" / "triggers" / f"{chk.SLUG}.yaml"
    check(path.exists(), "register() seeds the trigger definition")
    if not path.exists():
        return {}
    env = yaml.safe_load(path.read_text(encoding="utf-8"))
    src = env.get("trigger_source") or {}
    check(src.get("kind") == "schedule" and src.get("interval_s") == 86400,
          "…as a daily schedule source")
    check(src.get("catch_up") is True,
          "…with catch_up, which is where the startup pass comes from")
    check(env.get("system") is True,
          "…locked: vori telling you vori moved is not a row to delete")
    verb = (env.get("action") or {}).get("verb") or ""
    check("updates" in verb and "extensions" not in verb,
          "…and its action names its own work, not the extension check's")

    cb = engine._system_callbacks.get(chk.SLUG)
    check(cb is not None and cb[0] is chk.run_check and cb[1] == "updates",
          "run_check is the registered callback, owned by `updates`")

    # A second register() is a no-op on disk and does not double-claim.
    again = chk.register()
    check(again is None, "a second register() is idempotent")
    return env


def register_does_not_run_it() -> None:
    """Registration is bookkeeping. If it ever started calling the
    callback, this is the test that would take ten seconds."""
    from vori import triggers as engine
    from vori.updates import check as chk

    real = chk.run_check
    chk.run_check = lambda **kw: time.sleep(10)
    try:
        engine.unregister_system_trigger(chk.SLUG)
        t0 = time.monotonic()
        chk.register()
        elapsed = time.monotonic() - t0
    finally:
        chk.run_check = real
    check(elapsed < 1.0,
          f"register() never calls the callback (returned in {elapsed:.3f}s)")


def catch_up_and_off_thread(env: dict) -> None:
    from vori import triggers as engine
    from vori.extensions import trigger_state
    from vori.updates import check as chk

    slug = chk.SLUG
    fired = threading.Event()
    releasing = threading.Event()

    def slow_callback():
        fired.set()
        releasing.wait(15)
        return {"outcome": "started", "detail": "0.2.0 available"}

    engine.unregister_system_trigger(slug)
    engine.register_system_trigger(slug, schedule=86400.0,
                                   callback=slow_callback, owner="updates",
                                   seed=False)

    # A window missed while vori was off — the ordinary case for a daily
    # schedule and a machine that is not always on.
    trigger_state.update(slug, next_due_at=time.time() - 3600,
                         current_interval_s=86400)

    eng = engine.TriggerEngine(list_triggers=lambda: [env])
    t0 = time.monotonic()
    eng.start()
    started_in = time.monotonic() - t0

    ran = fired.wait(10)
    check(ran, "a missed window fires the check on the startup pass")
    check(started_in < 1.0,
          f"…and starting the engine returned in {started_in:.3f}s")
    check(fired.is_set() and eng.alive(),
          "…while the ten-second callback is still running, off the "
          "caller's thread")

    # The caller's thread is demonstrably free while the check is stuck.
    t1 = time.monotonic()
    for _ in range(3):
        eng.alive()
    check(time.monotonic() - t1 < 0.5,
          "…so nothing a boot does is queued behind it")

    releasing.set()
    eng.stop()
    engine.unregister_system_trigger(slug)


def a_failure_is_not_red(env: dict) -> None:
    """A background failure settles as `skipped`. `error` is what drives
    TR-12's back-off and marks the row red, and the network being down is
    expressly not an event (§2.4)."""
    from vori import triggers as engine
    from vori.extensions import trigger_state
    from vori.updates import check as chk

    slug = chk.SLUG
    engine.unregister_system_trigger(slug)
    engine.register_system_trigger(
        slug, schedule=86400.0, owner="updates", seed=False,
        callback=lambda: {"outcome": "skipped", "detail": "no answer within 5s"})
    trigger_state.update(slug, next_due_at=time.time() - 3600,
                         current_interval_s=86400, consecutive_errors=0)

    eng = engine.TriggerEngine(list_triggers=lambda: [env])
    fires = eng.startup_pass()
    check(any(f.outcome == "skipped" for f in fires),
          "a failed background check settles as skipped")
    st = trigger_state.get(slug)
    check(not st.get("consecutive_errors"),
          "…and never marks the trigger row red")
    check(float(st.get("current_interval_s") or 0) == 86400,
          "…and never widens the daily interval")
    engine.unregister_system_trigger(slug)


def wired_from_the_session() -> None:
    """The registration has to be on the boot path, before the engine
    starts, or the callback half is never handed over at all."""
    src = (pathlib.Path(__file__).resolve().parent.parent
           / "vori" / "session.py").read_text(encoding="utf-8")
    check("updates_check.register()" in src,
          "vori/session.py registers the check")
    check(src.index("updates_check.register()")
          < src.index("ext_boot.start_triggers()"),
          "…before it starts the trigger engine")


def main() -> int:
    print("\n\033[1mthe daily update check (§2.4)\033[0m\n")
    with tempfile.TemporaryDirectory() as td:
        home = pathlib.Path(td) / "vori-home"
        (home / "vault").mkdir(parents=True)
        os.environ["VORI_HOME"] = str(home)
        was = CFG.TRIGGERS
        CFG.TRIGGERS = True
        try:
            env = seeded_definition(home)
            register_does_not_run_it()
            if env:
                catch_up_and_off_thread(env)
                a_failure_is_not_red(env)
            wired_from_the_session()
        finally:
            CFG.TRIGGERS = was
            os.environ.pop("VORI_HOME", None)

    CFG.STATE_STORE = False
    n = 17
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
