#!/usr/bin/env python3
"""T2.1 — the platform seam's interfaces and its selection.

Two done conditions, and the second one is the one that matters:

1. `import vori.platform.services` runs on a machine with no OS libraries
   importable. Checked twice — by reading the source for a forbidden
   import, and by importing the module in a fresh interpreter and asserting
   that not one of `ctypes`, `fcntl`, `winreg`, `keyring`, `sounddevice`
   (and the rest) arrived in `sys.modules` behind it.

2. An override naming an unavailable implementation **refuses at start-up
   with the reason**, and does not fall back — including the case where the
   next candidate in the row would have worked perfectly well. That is
   ADR 0035's fail-closed rule applied to a name the operator typed
   (§2.8 item 3, FR-33), and a test that only asserted the happy path
   would pass against a selector that silently fell back.

The walk is exercised against a fixture package written to a temp dir
rather than against `darwin/*`, which T2.2 has not moved yet: this file has
to go red on a selector bug today, not in a fortnight.

Run:  python scripts/test_platform_select.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import capability as cap  # noqa: E402
from vori.platform import select, services  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def raises(exc, fn, *a, **kw):
    """(did it raise `exc`, the message)."""
    try:
        fn(*a, **kw)
    except exc as e:
        return True, str(e)
    except Exception as e:  # a different exception is a different bug
        return False, f"raised {type(e).__name__}: {e}"
    return False, "did not raise"


# ---------------------------------------------------------------------------
# The fixture package: implementations that exist only for this file
# ---------------------------------------------------------------------------

MODULE = textwrap.dedent('''\
    from vori.capability import Availability

    id = {name!r}
    service = {service!r}

    STATE = {{"verify_failures": {verify_failures}, "built": [], "stopped": []}}


    def available():
        return {availability}


    def build():
        return _Impl()


    class _Impl:
        def __init__(self):
            self.id = {impl_id!r} or id
            STATE["built"].append(self.id)

        def stop(self):
            STATE["stopped"].append(self.id)

    {verify}
    ''')

VERIFY = textwrap.dedent('''\
    def _verify(self):
        if STATE["verify_failures"] > 0:
            STATE["verify_failures"] -= 1
            return Availability.no("came up in pass-through")
        return Availability.yes()


    _Impl.verify = _verify
    ''')


def write_fixture(root: str, modname: str, *, name: str, service: str,
                  ok: bool = True, reason: str = "", impl_id: str = "",
                  verify_failures: int | None = None,
                  body: str | None = None) -> None:
    avail = ("Availability.yes()" if ok
             else f"Availability.no({reason!r})")
    src = body if body is not None else MODULE.format(
        name=name, service=service, availability=avail, impl_id=impl_id,
        verify_failures=0 if verify_failures is None else verify_failures,
        verify="" if verify_failures is None else VERIFY,
    )
    with open(os.path.join(root, f"{modname}.py"), "w") as f:
        f.write(src)


def fixture_package() -> str:
    """A package on `sys.path` holding every implementation the walk needs."""
    root = tempfile.mkdtemp(prefix="vori-platform-fixtures-")
    pkg = os.path.join(root, "fakeplat")
    os.makedirs(pkg)
    open(os.path.join(pkg, "__init__.py"), "w").close()
    A = services.AUDIO
    write_fixture(pkg, "good", name="good", service=A)
    write_fixture(pkg, "second", name="second", service=A)
    write_fixture(pkg, "nope", name="nope", service=A, ok=False,
                  reason="no canceller on this machine")
    write_fixture(pkg, "discovers", name="discovers", service=A,
                  impl_id="keyring.macOS.Keyring")
    write_fixture(pkg, "flaky", name="flaky", service=A, verify_failures=1)
    write_fixture(pkg, "passthrough", name="passthrough", service=A,
                  verify_failures=99)
    write_fixture(pkg, "mislabelled", name="somethingelse", service=A)
    write_fixture(pkg, "explodes", name="explodes", service=A,
                  body="raise RuntimeError('half a module')\n")
    sys.path.insert(0, root)
    return root


def C(name: str, module: str) -> select.Candidate:
    return select.Candidate(name, module, package="fakeplat")


def main() -> int:
    # The selector reads this variable for real; a developer who happens to
    # have one set must not change what this file measures.
    os.environ.pop(cap.OVERRIDE_ENV, None)
    fixture_package()
    A = services.AUDIO
    TARGET = "fixture-x64"

    def table(*cands, target: str = TARGET, service: str = A):
        return {service: {target: tuple(cands)}}

    def choose(tbl, target=TARGET, overrides=None, service=A):
        return select.choose(service, table=tbl, target=target,
                             overrides=overrides or {})

    # -- absence is a value, not an error, and not None --------------------
    a = cap.Absent(A, "no implementation for fixture-x64 in this release")
    check("Absent is truthy — a declared absence must not vanish into `if not slot:`",
          bool(a) is True)
    check("Absent renders as `absent: <reason>`",
          str(a) == "absent: no implementation for fixture-x64 in this release")
    check("Absent's report entry is §2.10's shape",
          a.as_report() == {"absent": a.reason})
    check("is_absent / reason_of read the slot",
          cap.is_absent(a) and cap.reason_of(a) == a.reason
          and not cap.is_absent(object()) and cap.reason_of(object()) is None)
    ok, msg = raises(ValueError, cap.Absent, A, "  ")
    check("an absence with no reason refuses to exist (FR-8)", ok, msg)
    ok, msg = raises(cap.CapabilityAbsent, lambda: a.start())
    check("reaching through an Absent refuses rather than no-opping",
          ok and "absent on this machine" in msg, msg)
    check("but reading it never raises",
          repr(a) and a.reason and hasattr(a, "capability"))
    ok, _ = raises(AttributeError, lambda: a.__deepcopy__)
    check("dunders still miss the ordinary way (copy, pickle)", ok)
    ok, msg = raises(cap.CapabilityAbsent, cap.require, a, door="test")
    check("require() refuses at the door with the reason",
          ok and a.reason in msg, msg)
    check("require() passes a present slot straight through",
          cap.require("impl", door="test") == "impl")

    # -- the target key ----------------------------------------------------
    check("arch spellings normalise to one key",
          cap.target_key("windows", "x64") == "windows-x64"
          and cap._ARCH["x86_64"] == "x64" and cap._ARCH["AMD64".lower()] == "x64"
          and cap._ARCH["aarch64"] == "arm64")
    check("this machine has a target key", "-" in cap.target_key())

    # -- the override string ----------------------------------------------
    check("overrides parse",
          cap.parse_overrides("stt=ct2, audio=wasapi_apm")
          == {"stt": "ct2", "audio": "wasapi_apm"})
    check("an empty override string is no overrides",
          cap.parse_overrides("") == {} and cap.parse_overrides(None) == {})
    for bad in ("sttct2", "stt=", "=ct2", "stt=ct2,stt=fixture"):
        ok, msg = raises(cap.SelectionRefused, cap.parse_overrides, bad)
        check(f"a malformed override refuses: {bad!r}", ok, msg)
    check("a seam only takes its own keys",
          cap.overrides_for(services.SERVICES, "stt=ct2,audio=x") == {"audio": "x"})

    # A key belonging to neither seam is refused — but only once the whole
    # namespace is knowable. With either seam's module unbuilt,
    # `known_capabilities()` is None and the check is skipped, because a
    # half-known namespace cannot tell a typo from the other seam's key.
    # Both states are forced here rather than inferred from what happens to
    # be in the tree today, so this stays a test of the rule.
    real_known = cap.known_capabilities
    cap.known_capabilities = lambda: ("stt",) + services.SERVICES
    ok, msg = raises(cap.SelectionRefused, cap.check_namespace, "audi=wasapi_apm")
    check("a key that is neither a role nor a service refuses",
          ok and "neither a role nor a service" in msg, msg)
    cap.check_namespace("stt=ct2,audio=x")   # both halves legal: no refusal
    cap.known_capabilities = lambda: None
    cap.check_namespace("audi=wasapi_apm")   # namespace unknowable: skipped
    cap.known_capabilities = real_known
    known = cap.known_capabilities()
    check("known_capabilities() is the union or None, never half of it",
          known is None or set(services.SERVICES) <= set(known),
          repr(known))

    # -- the service vocabulary -------------------------------------------
    check("eight services, minted once", len(services.SERVICES) == 8
          and len(set(services.SERVICES)) == 8)
    ok, msg = raises(services.UnknownService, select.choose, "keepawake")
    check("an unknown service name refuses — a typo must not read as an absence",
          ok, msg)
    check("every service has a row in the candidate table",
          set(select.CANDIDATES) == set(services.SERVICES))
    missing = [(s, t) for s in services.SERVICES
               for t in ("darwin-arm64", "windows-x64", "windows-arm64", "linux-x64", "linux-arm64")
               if not select.CANDIDATES[s].get(t)]
    check("all targets have a candidate for all eight services",
          not missing, repr(missing))
    arm = [(s, [c.name for c in select.CANDIDATES[s].get("windows-arm64", ())])
           for s in services.SERVICES]
    x64 = [(s, [c.name for c in select.CANDIDATES[s].get("windows-x64", ())])
           for s in services.SERVICES]
    check("windows-arm64 has a row for every service, the same candidates as x64 "
          "(the modules are ctypes over WASAPI/winreg, nothing arch-specific)",
          arm == x64 and all(names for _, names in arm), repr(arm))
    sel = select.choose(services.KEEP_AWAKE, target="windows-arm64")
    check("choose() on windows-arm64 finds its own row, not another target's",
          sel.tried and sel.tried[0].name == "set_thread_execution_state", repr(sel.tried))
    sel = select.choose(services.KEEP_AWAKE, target="windows-riscv64")
    check("an unlisted windows arch is a declared absence, never the x64 row",
          sel.absent and "windows-riscv64" in sel.reason, sel.describe())
    check("FILE_LOCK is available on linux-arm64 (Graviton)",
          services.FILE_LOCK in select.CANDIDATES
          and "linux-arm64" in select.CANDIDATES[services.FILE_LOCK],
          "linux-arm64 missing from FILE_LOCK candidates")
    check("no wildcard row: an OS service has no portable fallback",
          not any(cap.ANY in row for row in select.CANDIDATES.values()))
    dupes = [s for s, row in select.CANDIDATES.items()
             for t, cs in row.items()
             if len({c.name for c in cs}) != len(cs)]
    check("candidate names are unique within a row", not dupes, repr(dupes))

    # -- the walk ----------------------------------------------------------
    sel = choose(table(C("good", "good")))
    check("the first working candidate is chosen",
          not sel.absent and sel.name == "good" and sel.id == "good"
          and sel.describe() == "good", sel.describe())
    check("the winner is in candidates_tried with no reason against it",
          sel.tried == (cap.Tried("good"),), repr(sel.tried))

    sel = choose(table(C("nope", "nope"), C("second", "second")))
    check("an unavailable candidate is passed over for the next one",
          sel.name == "second" and sel.tried[0].name == "nope"
          and "no canceller" in sel.tried[0].why, repr(sel.tried))

    sel = choose(table(C("nope", "nope")))
    check("nothing available is an absence naming what was tried",
          sel.absent and "no canceller on this machine" in sel.reason,
          sel.reason)

    sel = choose(table(C("gone", "notbuilt")))
    check("a module that is not in the tree is absent, not an exception",
          sel.absent and "not built yet" in sel.reason, sel.reason)

    sel = choose({A: {}}, target="plan9-x64")
    check("a target with no row is §2.8's declared absence",
          sel.absent
          and sel.reason == cap.no_implementation("plan9-x64"), sel.reason)

    sel = choose(table(C("discovers", "discovers")))
    check("the report prints the id the implementation discovered for itself",
          sel.id == "keyring.macOS.Keyring" and sel.name == "discovers",
          f"{sel.name} / {sel.id}")

    # -- verify(): the live self-check, generalised (§2.8 item 2, §2.11.5) --
    sel = choose(table(C("flaky", "flaky")))
    check("a candidate that fails its self-check once is retried, not dropped",
          not sel.absent and sel.name == "flaky", sel.reason)

    import fakeplat.passthrough as pt  # noqa: E402  — fixture, written above
    pt.STATE["stopped"].clear()
    sel = choose(table(C("passthrough", "passthrough"), C("second", "second")))
    check("a candidate that never cancels is not available; the next is tried",
          sel.name == "second" and "pass-through" in sel.tried[0].why,
          repr(sel.tried))
    check("the rejected unit is closed, not left holding the microphone",
          len(pt.STATE["stopped"]) == select.VERIFY_ATTEMPTS,
          repr(pt.STATE["stopped"]))

    sel = choose(table(C("passthrough", "passthrough")))
    check("every candidate failing is an absence with a remedy-shaped reason",
          sel.absent and "no working implementation on this machine" in sel.reason,
          sel.reason)

    # -- a broken build is not a missing capability ------------------------
    ok, msg = raises(cap.SelectionRefused, choose, table(C("explodes", "explodes")))
    check("a module that raises on import refuses — that is a broken build",
          ok and "broken build" in msg, msg)
    ok, msg = raises(cap.SelectionRefused, choose,
                     table(C("mislabelled", "mislabelled")))
    check("a module filed under the wrong name refuses loudly",
          ok and "calls itself" in msg, msg)

    # -- the override: refuses, never falls back (FR-33, ADR 0035) ---------
    tbl = table(C("nope", "nope"), C("second", "second"))
    ok, msg = raises(cap.SelectionRefused, choose, tbl,
                     overrides={A: "nope"})
    check("an override naming an unavailable implementation refuses",
          ok and "no canceller on this machine" in msg, msg)
    check("...and says which override it was refusing",
          ok and "audio=nope" in msg, msg)
    sel_without = choose(tbl)
    check("...even though the next candidate would have worked — no fallback",
          ok and sel_without.name == "second", sel_without.name)

    ok, msg = raises(cap.SelectionRefused, choose, table(C("good", "good")),
                     overrides={A: "nosuchthing"})
    check("an override naming nothing at all refuses, and lists what is here",
          ok and "Known here: good" in msg, msg)

    two_targets = {A: {TARGET: (C("good", "good"),),
                       "windows-x64": (C("wasapi_apm", "second"),)}}
    ok, msg = raises(cap.SelectionRefused, choose, two_targets,
                     overrides={A: "wasapi_apm"})
    check("an override naming another target's implementation says so",
          ok and "windows-x64 implementation" in msg, msg)

    sel = choose(table(C("good", "good"), C("second", "second")),
                 overrides={A: "second"})
    check("an override that can be honoured is, and the report says (override)",
          sel.name == "second" and sel.overridden
          and sel.describe() == "second (override)", sel.describe())

    sel = choose(table(C("good", "good")), overrides={A: cap.OFF})
    check("`audio=none` is a declared absence, not a refusal",
          sel.absent and sel.reason == cap.DISABLED_BY_OVERRIDE
          and sel.overridden, sel.reason)

    # -- selection happens once --------------------------------------------
    select.reset()
    first = select.choose(services.FILE_LOCK)
    again = select.choose(services.FILE_LOCK)
    check("a service is selected once and cached — one poller, one unit",
          first is again)
    check("every service on this machine answers without raising, absent or not",
          all(isinstance(s, cap.Selection)
              for s in select.choose_all().values()))
    check("selections() hands out a copy the report cannot edit",
          select.selections() is not select.selections())
    select.reset()
    check("reset() forgets, so a test cannot poison the process's choice",
          select.selections() == {})

    # -- the device-enumeration seam: every DeviceChanges implementation ----
    from vori.platform.darwin import devices as mac_devices
    from vori.platform.linux import devices as linux_devices
    from vori.platform.windows import devices as win_devices

    class _NoApi:
        def current_pair(self):
            return services.DevicePair()

        def default_sink(self):
            return None

        default_source = default_sink

    impls = {"darwin": mac_devices.CoreAudioDevices(),
             "windows": win_devices.WindowsDeviceChanges(_NoApi()),
             "linux": linux_devices.LinuxDeviceChanges(_NoApi())}
    for name, impl in impls.items():
        check(f"{name} devices satisfy the DeviceChanges protocol "
              "(including available())",
              isinstance(impl, services.DeviceChanges))
    for name in ("windows", "linux"):
        try:
            listing = impls[name].available()
        except Exception as e:  # noqa: BLE001
            listing = e
        check(f"{name} available() is an unsupported listing, never a raise",
              isinstance(listing, services.DeviceListing)
              and listing.supported is False
              and listing.inputs == () and listing.outputs == ()
              and listing.why == "choosing a device is not available on "
                                 "this platform yet", repr(listing))
    check("DeviceRef.transport defaults to empty",
          services.DeviceRef(id="x").transport == "")

    # -- nothing OS-specific was imported to get here ----------------------
    forbidden = ["ctypes", "fcntl", "winreg", "msvcrt", "plistlib", "termios",
                 "pty", "keyring", "sounddevice", "numpy", "torch"]
    probe = (
        "import sys; before=set(sys.modules);"
        "import vori.platform.services, vori.platform.select, vori.capability;"
        "print(','.join(sorted((set(sys.modules)-before) & set(%r))))" % forbidden
    )
    env = dict(os.environ, PYTHONPATH=ROOT)
    r = subprocess.run([sys.executable, "-c", probe], capture_output=True,
                       text=True, env=env, timeout=60)
    check("the seam imports on a machine with no OS libraries",
          r.returncode == 0 and not r.stdout.strip(),
          (r.stdout + r.stderr).strip())

    src = "".join(open(os.path.join(ROOT, "vori", p)).read()
                  for p in ("capability.py", "platform/services.py",
                            "platform/select.py"))
    leaked = [m for m in forbidden
              if f"\nimport {m}" in src or f"\nfrom {m}" in src]
    check("...and says nothing OS-specific in its own source either",
          not leaked, repr(leaked))

    failed = _results.count(False)
    print(f"\n{len(_results) - failed}/{len(_results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
