from __future__ import annotations

import argparse
import faulthandler
import os
import sys
import threading
import traceback

from .config import CFG

# A native crash (PortAudio, COM, ctranslate2 — an access violation, not a
# Python exception) used to leave an empty log and a bare exit code
# (graceful-failure audit G3, finding #5). `faulthandler` writes a minimal
# C-level traceback on a fatal signal. It used to write only to stderr, and
# stderr is a terminal scrollback nobody keeps: a SIGSEGV in
# `Pa_OpenStream` lost the very Python frame that would have named the
# thread. So it now writes to
# `~/.vori/logs/faulthandler.log`. `faulthandler` takes ONE file, so stderr
# cannot be a second live target; instead the next start copies whatever a
# crashed run left behind to stderr (where the desktop shell's redirect into
# `session.log` picks it up) and moves it to `faulthandler.previous.log`.
# If the file cannot be opened it is stderr only, exactly as before.
# Enabled at import time, before argument parsing or anything else that
# could itself crash first.
_FAULT_LOG = None       # kept open for the life of the process: faulthandler
                        # holds only its fd, so a closed file means no trace


def _enable_faulthandler() -> None:
    global _FAULT_LOG
    try:
        from .storage import paths
        logs = paths.logs()
        logs.mkdir(parents=True, exist_ok=True)
        path = logs / "faulthandler.log"
        try:
            if path.stat().st_size > 0:
                crashed = path.read_text(encoding="utf-8", errors="replace")
                print("[faulthandler] the previous run crashed:\n" + crashed,
                      file=sys.stderr)
                os.replace(path, logs / "faulthandler.previous.log")
        except FileNotFoundError:
            pass
        _FAULT_LOG = open(path, "a", buffering=1, encoding="utf-8")
        faulthandler.enable(file=_FAULT_LOG)
    except Exception:       # noqa: BLE001 — a crash log is never worth a crash
        _FAULT_LOG = None
        faulthandler.enable(file=sys.stderr)


_enable_faulthandler()


def _thread_excepthook(args: threading.ExceptHookArgs) -> None:
    """An uncaught exception on any thread used to vanish into whatever
    silently ate it (a `Thread.run` default, or nothing at all) — the
    session kept "running" with one less worker and no record of why. This
    is the process-wide fallback for a thread that predates `_guarded`
    (`session.py`) or isn't covered by it; it only logs, since a thread that
    already died cannot be un-killed from here."""
    name = args.thread.name if args.thread is not None else "?"
    try:
        print(f"[thread:{name}] uncaught exception:", file=sys.stderr)
        traceback.print_exception(
            args.exc_type, args.exc_value, args.exc_traceback, file=sys.stderr)
    except Exception:       # noqa: BLE001 — a logging failure must not
        pass                 # take down the thread that is already dying


threading.excepthook = _thread_excepthook


def main() -> int:
    p = argparse.ArgumentParser(
        prog="ginu",
        description="Converse with your Claude CLI by voice.",
    )
    p.add_argument("-C", "--workdir", help="project the CLI should see (default: cwd)")
    p.add_argument("--model", help="model alias, e.g. opus / sonnet")
    p.add_argument("--voice", help=f"Kokoro voice (default: {CFG.KOKORO_VOICE})")
    p.add_argument("--whisper", help="whisper model repo")
    p.add_argument("--input-device", help="mic: index or name fragment")
    p.add_argument("--output-device", help="speaker: index or name fragment")
    p.add_argument("--speaker", action="store_true",
                   help="speaker mode: use Apple's echo canceller instead of earphones")
    p.add_argument("--no-barge-in", action="store_true", help="don't listen while speaking")
    p.add_argument("--text", action="store_true",
                   help="start in text mode; the mic still opens, speech just "
                        "doesn't create turns (/voice or ctrl-T to switch)")
    p.add_argument("--no-mic", dest="no_ears", action="store_true",
                   help="don't open a microphone at all — judge how it talks "
                        "without also debugging how it hears")
    p.add_argument("--mute", action="store_true",
                   help="same as --text: start in text mode with the speaker off")
    p.add_argument("--save-audio", action="store_true", help="keep utterance wavs")
    p.add_argument("--verify-weights", action="store_true",
                   help="re-hash every model weight at boot instead of "
                        "trusting its size; a file that doesn't match is "
                        "refused by name, never downloaded over")
    p.add_argument("--debug", action="store_true")
    # Subcommands are optional: bare `vori` (with any flags above) still runs
    # the session, exactly as before. `autostart` is the first — proposal §1.
    sub = p.add_subparsers(dest="cmd")
    auto = sub.add_parser(
        "autostart",
        help="start Ginu named-only when you log in (off unless enabled)")
    auto.add_argument("action", choices=["enable", "disable", "status"])
    perms = sub.add_parser(
        "permissions",
        help="standing permission grants — list, grant, revoke (proposal §2)")
    perms.add_argument("action", nargs="?", default="list",
                       choices=["list", "grant", "revoke"])
    perms.add_argument("action_class", nargs="?", default="")
    logs = sub.add_parser(
        "logs", help="what Ginu stores about you, and how to remove it")
    logs.add_argument("action", choices=["purge"])
    logs.add_argument("--all", action="store_true",
                      help="the nuclear option: transcripts, notes, task "
                           "records, learned voice/rhythm state — everything "
                           "personal, gone")
    sessions = sub.add_parser(
        "sessions",
        help="how long Ginu has actually been used, by day — derived from "
             "the turn-taking log, no session need be running")
    sessions.add_argument("action", nargs="?", default="report",
                          choices=["report"])
    dev = sub.add_parser(
        "dev",
        help="developer plumbing — `dev link` tells the Ginu app to start "
             "this checkout (onboarding design §3.1)")
    dev.add_argument("action", nargs="?", default="link",
                     choices=["link", "unlink", "status"])
    args = p.parse_args()

    # A Dock/Finder launch has a minimal PATH; merge the real one before any
    # CLI probe or spawn (workers and one-shot calls inherit os.environ).
    if args.cmd is None:
        from .onboarding import pathprobe
        pathprobe.bootstrap_environ()

    if args.cmd == "dev":
        from . import devlink

        actions = {"link": devlink.link, "unlink": devlink.unlink,
                   "status": devlink.status}
        print(actions[args.action]())
        return 0

    if args.cmd == "autostart":
        from . import autostart

        actions = {"enable": lambda: autostart.enable(args.workdir),
                   "disable": autostart.disable, "status": autostart.status}
        print(actions[args.action]())
        return 0

    if args.cmd == "permissions":
        from . import permctl

        return permctl.main(
            [args.action] + ([args.action_class] if args.action_class else []))

    if args.cmd == "logs":
        from . import purge

        print(purge.purge(everything=getattr(args, "all", False)))
        return 0

    if args.cmd == "sessions":
        from . import session_time

        days = session_time.report(CFG.TURN_LOG_PATH)
        if not days:
            print("no session activity recorded yet")
        else:
            for day, duration in days.items():
                print(f"{day}  {duration}")
        return 0

    if args.workdir:
        CFG.WORKDIR = os.path.abspath(os.path.expanduser(args.workdir))
    if args.model:
        CFG.MODEL = args.model
    if args.voice:
        CFG.KOKORO_VOICE = args.voice
    if args.whisper:
        CFG.WHISPER_MODEL = args.whisper
    if args.input_device:
        CFG.INPUT_DEVICE = args.input_device
    if args.output_device:
        CFG.OUTPUT_DEVICE = args.output_device
    if args.speaker:
        CFG.SPEAKER_MODE = True
        # Asking for speaker mode by name is an assertion, not a hypothesis —
        # don't then play a probe and potentially argue with it.
        CFG.COUPLING_PROBE = False
    if args.no_barge_in:
        CFG.BARGE_IN = False
    if args.save_audio:
        CFG.SAVE_AUDIO = True
    if args.verify_weights:
        # The environment, not `CFG`: the weight check runs on a thread
        # that imports `inference.weights` lazily, and in workers, which
        # are separate processes that inherit the environment and nothing
        # else. `weights._verify_requested()` is the only reader.
        os.environ["VORI_VERIFY_WEIGHTS"] = "1"
    if args.debug:
        CFG.DEBUG = True
        # Asking for debug is asking for everything, and the measurements are
        # part of everything — they just aren't part of a conversation, which
        # is why they default off on their own.
        CFG.DIAGNOSTICS = True

    from . import termination
    from .session import VoiceSession

    # SIGTERM/SIGHUP take the ctrl-C path into `shutdown()` (T10). Main
    # thread only, and before the session builds anything worth tearing down.
    termination.install()

    # `--mute` and `--text` are the same request now (modeone): start with
    # the speaker off. There is no third state for them to disagree about.
    session = VoiceSession(text_mode=args.text or args.mute,
                           no_ears=args.no_ears)
    session.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
