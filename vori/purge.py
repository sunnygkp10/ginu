"""`vori logs purge` — what is stored about you leaves when you say so.

Proposal §4.5, and the honesty positioning in §4.6: privacy you can verify,
which includes verifying deletion. Everything vori keeps is plain files
under two roots (~/.vori and the transcript directory), so purging is
`rm`-shaped — no database to vacuum, no cloud to petition.

Two levels, deliberately:
- **purge** (default): the derived and diagnostic layer — session
  transcripts, continuity notes, task records, the tuning logs. What the user
  said and what the machine wrote down about the days. Machine state that is
  merely *about the machine* (the rhythm prior, the TTS cache) survives, so
  the next session still starts warm.
- **purge --all**: the nuclear option. Everything above plus the learned
  voice state — the owner print and rhythm prior are derived from their voice,
  which makes them personal data, not tuning — and the caches. Standing
  permission grants survive even this: they are policy the user set, not data
  about them, and deleting a security control as a side effect of a privacy
  action would be a trap.
"""
from __future__ import annotations

import os
import shutil

from .config import CFG
from .storage import paths

_VORI = str(paths.home())


# The DECLARED manifest of everything vori writes (state/22). Phase 0 found
# the old list had drifted — files a privacy promise didn't know existed.
# Every entry names its class:
#   "purge"   — removed by plain purge (what the user said, what was written about
#               the days)
#   "nuclear" — removed only with --all (derived from their voice/machine but
#               still personal or merely cache)
#   "keep"    — never purged, with the reason stated
# A file that exists on disk but not here is a bug the manifest test should
# catch, not a silent survivor.
def manifest() -> list[tuple[str, str, str]]:
    return [
        (CFG.TRANSCRIPT_DIR, "session transcripts", "purge"),
        (str(paths.state() / "runtime"), "continuity notes and greetings",
         "purge"),
        (os.path.join(_VORI, "tasks"), "worker task records (and their "
         "archive)", "purge"),
        (str(paths.logs()), "conversation and machine logs", "purge"),
        (str(paths.home() / "install.json"),
         "usage-statistics installation identifier", "nuclear"),
        (os.path.join(_VORI, "state"), "state snapshots (shape of the "
         "session, never words)", "purge"),
        (os.path.expanduser(CFG.TURN_LOG_PATH), "turn-taking tuning log",
         "purge"),
        (os.path.expanduser(CFG.DROP_LOG_PATH), "dropped-utterance log",
         "purge"),
        (os.path.expanduser(CFG.CTX_LOG_PATH),
         "context-size and latency log", "purge"),
        (os.path.expanduser(CFG.PERMISSIONS_LOG_PATH),
         "permission decision log", "purge"),
        (os.path.expanduser(CFG.REMOTE_LOG_PATH),
         "remote connection log", "purge"),
        (os.path.join(_VORI, "primers"), "workspace primers", "purge"),
        (str(paths.pages()), "saved scratchpad pages and their recordings",
         "purge"),
        (os.path.expanduser(CFG.RHYTHM_PRIOR_PATH),
         "learned speech-rhythm prior", "nuclear"),
        (os.path.expanduser(CFG.EAGERNESS_OFFSET_PATH),
         "learned turn-taking eagerness offset", "nuclear"),
        (os.path.expanduser(CFG.OWNER_PRINT_PATH), "owner voiceprints",
         "nuclear"),
        (os.path.expanduser(CFG.OWNER_PRINT_PATH) + ".v1",
         "the pre-per-microphone voiceprint, kept for going back a version",
         "nuclear"),
        (os.path.join(_VORI, "coupling.json"),
         "per-device acoustic measurements", "nuclear"),
        (os.path.join(_VORI, "tts-cache"), "synthesised-phrase cache",
         "nuclear"),
        (os.path.join(_VORI, "oneshot"), "one-shot scratch dir", "nuclear"),
        (str(paths.desk()), "your research, drafts and every task's "
         "handover (the desk)", "nuclear"),
        (os.path.join(_VORI, "worktrees"),
         "worker worktrees (working copies of YOUR repos — clean up via "
         "git, not a privacy purge)", "keep"),
        (os.path.join(_VORI, "run"), "the session socket (runtime plumbing)",
         "keep"),
        (os.path.join(_VORI, "speech-rate.json"),
         "speech-speed preference (a setting the user chose, not data about the user)",
         "keep"),
        (os.path.join(_VORI, "volume.json"),
         "output-volume preference (same rule)", "keep"),
        (os.path.join(_VORI, "audio-choice.json"),
         "the microphone and speaker the user picked (same rule)", "keep"),
        (os.path.join(_VORI, "voice.json"),
         "voice and tone preference (same rule)", "keep"),
        (os.path.expanduser(CFG.PERMISSIONS_GRANTS_PATH),
         "standing permission grants (policy the user set; deleting a security "
         "control as a privacy side effect would be a trap)", "keep"),
        (os.path.join(_VORI, "secrets"),
         "the remote bearer secret (rotate it deliberately, never as a "
         "side effect)", "keep"),
        (os.path.join(_VORI, "first-run.json"),
         "first-run, agreement and usage-reporting records (the proof you "
         "agreed; a privacy purge must not erase the record that you "
         "agreed)", "keep"),
    ]


def purge(everything: bool = False) -> str:
    removed, missing = [], 0
    for path, what, cls in manifest():
        if cls == "keep":
            continue
        if cls == "nuclear" and not everything:
            continue
        path = os.path.expanduser(path)
        try:
            if os.path.isdir(path):
                shutil.rmtree(path)
            elif os.path.exists(path):
                os.remove(path)
            else:
                missing += 1
                continue
            removed.append(what)
        except OSError as e:
            removed.append(f"{what} — FAILED: {e}")
    if not removed:
        return "nothing stored — already clean"
    lines = [f"removed: {w}" for w in removed]
    if not everything:
        lines.append("(learned voice state kept — `ginu logs purge --all` "
                     "removes that too)")
    return "\n".join(lines)
