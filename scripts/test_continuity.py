"""state/2 T2 — the conversation ref and the pure decide().
Covers every branch of decide() (§9 step 3), the exact-six-hour boundary,
incognito, and a corrupt or missing ref on disk — which must fall back to
fresh and never raise.

    python scripts/test_continuity.py
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import uuid

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori import continuity  # noqa: E402
from vori.config import CFG  # noqa: E402

FAILS: list[str] = []
RAN: list[str] = []


def check(ok: bool, what: str) -> None:
    RAN.append(what)
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


NOW = 1_790_012_345.0
WINDOW = 21_600  # 6h, CFG.RESUME_WINDOW_S's default
SID = str(uuid.uuid4())
WORKDIR = "/Users/alex/code/ginu"
PLATFORM = "claude"


def base_ref(**over) -> dict:
    ref = {
        "schema_version": 1,
        "conversation_id": "conv_20260928T083012Z_3f9a",
        "platform": PLATFORM,
        "cli_session": SID,
        "cli_workdir": WORKDIR,
        "model": "claude-opus-5-5",
        "started_at": NOW - 3600,
        "last_user_turn_at": NOW - 3600,
        "ctx_tokens": 1000,
        "vori_sessions": ["20260928-083012"],
        "previous": {},
    }
    ref.update(over)
    return ref


def decide(ref: dict, **over) -> continuity.Decision:
    kwargs = dict(
        ref=ref,
        now=NOW,
        workdir=WORKDIR,
        platform=PLATFORM,
        incognito=False,
        window_s=WINDOW,
        jsonl_ok=True,
    )
    kwargs.update(over)
    return continuity.decide(**kwargs)


def test_decide_branches() -> None:
    print("\n\033[1mdecide() branches\033[0m\n")

    # 1. same folder, within the window -> resume
    d = decide(base_ref())
    check(d.resume and d.cli_session == SID and d.reason == "resumed",
          "within the window, same folder, same platform -> resume")
    check(d.conversation_id == "conv_20260928T083012Z_3f9a",
          "resume keeps the ref's own conversation_id")
    check(d.gap_s == 3600, f"gap_s is the real gap (got {d.gap_s})")

    # 2. no ref at all (first run) -> fresh, missing
    d = decide({})
    check(not d.resume and d.reason == "missing" and d.cli_session is None,
          "no ref (first run) -> fresh, reason missing")
    check(d.conversation_id.startswith("conv_"),
          "a fresh decision still mints a conversation_id")

    # 3. None instead of {} -> same, never raises
    d = decide(None)  # type: ignore[arg-type]
    check(not d.resume and d.reason == "missing", "ref=None -> fresh, missing (no raise)")

    # 4. incognito -> fresh, and short-circuits before the ref is even read
    d = decide(base_ref(), incognito=True)
    check(not d.resume and d.reason == "incognito",
          "incognito -> fresh, reason incognito, ref ignored")

    # 5. workdir changed -> fresh, workdir
    d = decide(base_ref(cli_workdir="/Users/alex/code/other-repo"))
    check(not d.resume and d.reason == "workdir", "different workdir -> fresh, reason workdir")

    # 6. platform changed -> fresh, platform
    d = decide(base_ref(platform="codex"))
    check(not d.resume and d.reason == "platform", "different platform -> fresh, reason platform")

    # 7. model changed -> still resumes (§12: recorded for the record only)
    d = decide(base_ref(model="claude-haiku-4-5-20251001"))
    check(d.resume, "model changed alone -> still resume (§12)")

    # 8. jsonl precheck failed -> fresh, missing
    d = decide(base_ref(), jsonl_ok=False)
    check(not d.resume and d.reason == "missing",
          "jsonl_ok=False -> fresh, reason missing")

    # 9. exactly six hours since the last turn -> still resume (inclusive)
    d = decide(base_ref(last_user_turn_at=NOW - WINDOW))
    check(d.resume and d.reason == "resumed",
          "gap == window_s exactly -> resume (boundary is inclusive)")
    check(d.gap_s == WINDOW, f"gap_s at the boundary is {WINDOW} (got {d.gap_s})")

    # 10. one second past six hours -> fresh, window
    d = decide(base_ref(last_user_turn_at=NOW - WINDOW - 1))
    check(not d.resume and d.reason == "window",
          "gap == window_s + 1s -> fresh, reason window")

    # 11. one second under six hours -> resume
    d = decide(base_ref(last_user_turn_at=NOW - WINDOW + 1))
    check(d.resume, "gap == window_s - 1s -> resume")

    # 12. ref missing cli_session (rotated, no init event yet) -> fresh, missing
    d = decide(base_ref(cli_session=""))
    check(not d.resume and d.reason == "missing",
          "ref with no cli_session yet -> fresh, reason missing")

    # 13. ref missing conversation_id -> fresh, missing, never raises
    d = decide(base_ref(conversation_id=""))
    check(not d.resume and d.reason == "missing",
          "ref with no conversation_id -> fresh, reason missing")

    # 14. last_user_turn_at is not a number (corrupt-but-parseable ref) -> fresh, missing
    d = decide(base_ref(last_user_turn_at="not-a-number"))
    check(not d.resume and d.reason == "missing",
          "non-numeric last_user_turn_at -> fresh, reason missing (no raise)")

    # 15. clock skew: last turn appears to be in the future -> gap floors at 0, resume
    d = decide(base_ref(last_user_turn_at=NOW + 100))
    check(d.resume and d.gap_s == 0.0,
          "last_user_turn_at after now -> gap floors at 0, still resume")


def test_read_write_rotate() -> None:
    print("\n\033[1mread() / write() / rotate() on disk\033[0m\n")
    orig_state_dir = CFG.STATE_DIR
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_DIR = td
        try:
            path = continuity._path()

            # 1. no file yet -> {}
            check(continuity.read() == {}, "no ref file -> read() is {}")

            # 2. round-trip a valid ref
            ref = base_ref()
            continuity.write(ref)
            got = continuity.read()
            check(got == ref, "write() then read() round-trips the ref")
            check(oct(os.stat(path).st_mode & 0o777) == "0o600", "ref file is 0600")

            # 3. missing/corrupt JSON -> quarantined, read() is {}, never raises
            with open(path, "w", encoding="utf-8") as f:
                f.write("{not json")
            got = continuity.read()
            check(got == {}, "corrupt JSON -> read() falls back to {} (no raise)")
            bad = [p for p in os.listdir(td) if p.startswith("conversation_ref.bad-")]
            check(len(bad) == 1 and bad[0].endswith(".json"),
                  f"the corrupt file was quarantined beside the ref (found {bad!r})")
            check(not os.path.exists(path),
                  "the quarantined path no longer sits at conversation_ref.json")

            # 4. unknown schema_version -> quarantined, {}
            for p in list(os.listdir(td)):
                os.remove(os.path.join(td, p))
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"schema_version": 99, "conversation_id": "x"}, f)
            check(continuity.read() == {}, "unknown schema_version -> fresh ({})")

            # 5. cli_session that isn't a UUID -> quarantined, {}
            for p in list(os.listdir(td)):
                os.remove(os.path.join(td, p))
            bad_ref = base_ref(cli_session="not-a-uuid")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(bad_ref, f)
            check(continuity.read() == {}, "cli_session not a UUID -> fresh ({})")

            # 6. a JSON value that isn't an object at all -> {}
            for p in list(os.listdir(td)):
                os.remove(os.path.join(td, p))
            with open(path, "w", encoding="utf-8") as f:
                json.dump([1, 2, 3], f)
            check(continuity.read() == {}, "ref file holding a JSON array -> fresh ({})")

            # 7. rotate() moves current into previous, mints a new id
            for p in list(os.listdir(td)):
                os.remove(os.path.join(td, p))
            current = base_ref()
            new_id = continuity.mint_conversation_id(NOW)
            rotated = continuity.rotate(current, ended_how="window",
                                         new_conversation_id=new_id, now=NOW)
            check(rotated["conversation_id"] == new_id, "rotate() installs the new conversation_id")
            check(rotated["cli_session"] == "", "rotate() clears cli_session for the new current")
            check(rotated["previous"]["conversation_id"] == current["conversation_id"],
                  "rotate() carries the old conversation_id into previous")
            check(rotated["previous"]["ended_how"] == "window",
                  "rotate() records why the old conversation ended")
            check(rotated["previous"]["ended_at"] == NOW, "rotate() stamps ended_at with now")

            # 8. rotate({}) (first run) never raises, previous is empty
            rotated = continuity.rotate({}, ended_how="missing",
                                         new_conversation_id=new_id, now=NOW)
            check(rotated["previous"] == {}, "rotate({}) -> empty previous, no raise")
        finally:
            CFG.STATE_DIR = orig_state_dir


def test_engine_switch_install() -> None:
    """Engine switching §4.2: the setting and the ref land together at a
    cross-engine `swap_install`, so the next boot's `decide()` resumes the
    switched conversation instead of starting fresh on a platform mismatch
    — and a switch that has not landed never resumes a session id on the
    wrong CLI."""
    print("\n\033[1mengine switch: the ref and the engine setting land together\033[0m\n")
    from types import SimpleNamespace
    orig = (CFG.STATE_DIR, CFG.INCOGNITO, os.environ.get("VORI_HOME"))
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_DIR = td
        CFG.INCOGNITO = False
        os.environ["VORI_HOME"] = os.path.join(td, "home")
        try:
            from vori import models
            from vori.session import VoiceSession
            models._settings_path().parent.mkdir(parents=True, exist_ok=True)
            models.write_engine_settings(platform="claude")
            continuity.write(base_ref(platform="claude"))

            sess = VoiceSession.__new__(VoiceSession)
            sess.bridge = SimpleNamespace(platform="claude", alive=True)
            sess._session_id = "20261113-120000"
            sess._state_session = None
            sess._cli_auth = {}
            sess._main_gate = None
            codex_sid = str(uuid.uuid4())
            replacement = SimpleNamespace(
                platform="codex", session_id=codex_sid, workdir=WORKDIR,
                model="gpt-6-astra",
                _vori_switch_prompt=("CORE+codex", "CORE+codex+rules"))

            # Something moved the setting back between the click and the
            # install (another tab, setup): the install re-asserts it.
            VoiceSession.swap_install(sess, replacement)
            ref = continuity.read()
            check(ref.get("platform") == "codex" and ref.get("cli_session") == codex_sid,
                  "the ref names the new engine and its session id")
            check(models.read_engine_settings()["platform"] == "codex",
                  "the engine setting says the same engine")
            check(sess._system_prompt == "CORE+codex+rules"
                  and sess._core_prompt == "CORE+codex",
                  "the session adopts the prompt the replacement was built on")
            check(callable(getattr(replacement, "on_auth_failed", None))
                  and callable(getattr(replacement, "on_task_event", None)),
                  "the new engine's auth-failure and task-event hooks are wired")
            platform = models.engine_status()["platform"]
            got = continuity.decide(ref, now=NOW, workdir=WORKDIR,
                                    platform=platform, incognito=False,
                                    window_s=WINDOW, jsonl_ok=True)
            check(got.resume and got.cli_session == codex_sid,
                  f"a reboot resumes the switched conversation (reason {got.reason!r})")

            # Not yet landed: setting already on the target, ref still on
            # the source. Fresh, never a Claude id handed to Codex.
            continuity.write(base_ref(platform="claude"))
            got = continuity.decide(continuity.read(), now=NOW, workdir=WORKDIR,
                                    platform="codex", incognito=False,
                                    window_s=WINDOW, jsonl_ok=True)
            check(not got.resume and got.reason == "platform",
                  "a reboot before the switch lands starts fresh, never resumes "
                  "a session id on the wrong CLI")

            # A same-engine swap leaves the setting alone.
            models.write_engine_settings(platform="claude")
            sess.bridge = SimpleNamespace(platform="claude", alive=True)
            same = SimpleNamespace(platform="claude", session_id=str(uuid.uuid4()),
                                   workdir=WORKDIR, model="opus")
            VoiceSession.swap_install(sess, same)
            check(models.read_engine_settings()["platform"] == "claude"
                  and not hasattr(same, "on_auth_failed"),
                  "a same-engine swap install is unchanged")
        finally:
            CFG.STATE_DIR, CFG.INCOGNITO = orig[0], orig[1]
            if orig[2] is None:
                os.environ.pop("VORI_HOME", None)
            else:
                os.environ["VORI_HOME"] = orig[2]


def main() -> int:
    total_before = len(RAN)
    test_decide_branches()
    test_read_write_rotate()
    test_engine_switch_install()
    n = len(RAN) - total_before
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
