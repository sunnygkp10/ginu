"""One realistic instance of every slice — the worked examples.

Lifted from the Phase 0 survey and the design prompt's Section D: the
`backchannel` agent record is a real record from disk, the permission ask
is the real push example, the settings values are the live ones. Tests and
the fake server feed on these; every field a client renders exists here.
"""

from __future__ import annotations

from .. import brand
from .schema import (AccountSlice, AgentsLiveSlice, AgentsNewsSlice, AgentsSlice,
                     AttentionSlice, AvatarSlice,
                     ConversationSlice, IdeSlice, ExtActivitySlice, ExtensionsSlice,
                     MachineChannelSlice, MachineSlice, MemoryMetaSlice,
                     PermissionsSlice, ProfileSlice, ReviewSlice,
                     SessionSlice, SettingsSlice, ProjectsSlice, ShellsSlice,
                     StreamsSlice, UpdatesSlice, NoticesSlice, is_live_view, news_view)


def session() -> SessionSlice:
    return SessionSlice(
        mode="normal", mic_attention="voice", incognito=False,
        activity="listening", activity_detail="Edit 3.2s",
        transport="local",
        remote={"state": "connected", "capability": "display",
                "remaining_s": 5460, "peer_columns": 40},
        started_at=1787653211.4, duration_s=8061,
        model="claude-opus-5", permission_mode="bypassPermissions",
        cpu_pct=23.4, mem_pct=61.0, speaker_muted=False, mic_muted=False,
        landing=False,
        greeting={"heading": "Good morning, Alex.",
                  "body": "Tuesday you finished the retry design. Its review "
                          "is still open, and nothing else moved overnight."},
        pairing={"url": "https://mac.local:8787?t=SECRET", "passcode": "041732"},
        audio={"backend": "native", "client": "ready",
               "posture": "speakers", "engine": "unknown"},
        # A session well past its first run: every step answered, nothing
        # to show, weights already on disk. The onboarding screens' own
        # fixtures (onboarding-gate, onboarding-prereqs-missing,
        # onboarding-import) are the page's, because they are states a
        # healthy live server cannot be asked to produce on demand.
        onboarding={"step": "", "steps": {"prereqs": "done", "engine": "done",
                                          "import": "skipped", "finish": "done"},
                    "prereqs": [], "clis": [], "engine": "claude",
                    "agreement": {"version": "1", "accepted_at": "2026-09-15T09:12:03Z"},
                    "scan": {"state": "idle", "groups": [], "roots": []},
                    "import": {"state": "idle", "done": 0, "total": 0,
                               "errors": []}},
        models_ready=True,
        weights={"stage": "ready", "file": "", "done": 0, "total": 0,
                 "eta_s": 0, "total_bytes": 0, "error": ""},
    )


def conversation() -> ConversationSlice:
    return ConversationSlice(
        lines=[
            {"kind": "you", "text": "how far along is the auth refactor?"},
            {"kind": "claude", "text": "The worker finished the token path — "
                                       "two files changed, tests green."},
            {"kind": "notice", "text": "worker 'auth-refactor' finished"},
            {"kind": "you", "text": "wait, which tests?"},
            {"kind": "mark", "text": "resumed after 12 minutes away"},
        ],
        pending=["The retry wrapper is next.", "Then the integration test."],
        speaking={"text": "The worker finished the token path.", "spoken_chars": 21},
        partial="so what I want is",
        turn_active=True,
        turn_tools=["reading session.py", "searching for CFG"],
        turn_count=41,
    )


def agents() -> AgentsSlice:
    return AgentsSlice(agents={
        "backchannel": {
            "label": "backchannel", "role": "specialist", "status": "finished",
            "model": "sonnet",
            "task": "Investigate a real bug from a live voice session: "
                    "background speech was accepted as a user turn…",
            "session_id": "f5a55d08-2c01-47f3-aa25-7ad9a456eceb",
            "pid": 48112,
            "worktree_path": "~/.vori/worktrees/backchannel",
            "base_branch": "interface", "base_commit": "8ae45ee",
            "branch": "vori/backchannel", "commits": 3, "dirty_files": 0,
            "run_id": "backchannel@1787117599", "seen_at": 0.0,
            "spawned_at": 1787117599.8, "updated_at": 1787118866.5,
            "tool_uses": 48, "blocked_since": 0.0, "question": "",
            "summary": "Background speech got accepted because the "
                       "owner-verification gate is turned off and nothing "
                       "checks if the audio was addressed to the system.",
            "tail": [
                "⟩ Bash  git -C ~/.vori/worktrees/backchannel status --short",
                "Reading session.py to trace the barge path.",
                "⟩ Edit  vori/ears.py  +12 −3",
            ],
        },
        "tickets": {
            "label": "tickets", "role": "analyst", "status": "blocked",
            "model": "sonnet", "task": "Sweep the open tickets…",
            "session_id": "aa00…", "pid": 48544,
            "worktree_path": "~/.vori/worktrees/tickets",
            "base_branch": "interface", "base_commit": "8ae45ee",
            "spawned_at": 1787268000.0, "updated_at": 1787268310.4,
            "tool_uses": 12, "blocked_since": 1787268310.4,
            "question": "permission to delete outside the workspace: /tmp/vori90",
            "summary": "", "tail": ["⟩ Bash  rm -rf /tmp/vori90"],
        },
    }, scratchpad={"agent": "backchannel", "opened_at": 1787653900.0})


def attention() -> AttentionSlice:
    return AttentionSlice(
        queue=[
            {"text": "the 'auth-refactor' task needs permission to force-push to main",
             "source": "task", "priority": 90, "tag": "auth-refactor",
             "ref": "permission", "queued_at": 1787653905.5, "expires_at": None},
            {"text": "the 'tickets' task is blocked and needs an answer",
             "source": "task", "priority": 32, "tag": "tickets",
             "ref": "blocked", "queued_at": 1787653850.0, "expires_at": None},
            {"text": "the 'echo' task finished", "source": "task", "priority": 12,
             "tag": "echo", "ref": "", "queued_at": 1787653860.0,
             "expires_at": 1787654100.0},
        ],
        awaiting_answer=True,
        pending_consent={"label": "auth-refactor", "obj": "force-push to main"},
        pacing={"gap_s": 11.0, "nudge_gap_s": 45.0, "unanswered": 0,
                "muted": False, "silent_until": 0.0},
    )


def permissions() -> PermissionsSlice:
    return PermissionsSlice(
        pending=[{
            "agent": "auth-refactor", "action_class": "push",
            "obj": "push to origin main", "irreversible": True,
            "asked_at": 1787653905.5,
            "tool_input": {"command": "git push origin main"},
            "tool": "Bash", "can_always": False, "tool_label": "Bash",
            "server": "", "can_always_server": False,
            "restorable": False,
        }, {
            # The other half of the permission story, and the reason the
            # narrow tiers exist: an MCP tool, offering both "this tool" and
            # "all chrome-devtools tools". The irreversible push above
            # offers neither. Side by side, the two cards ARE the rule.
            "agent": "perf-check", "action_class": "unknown",
            "obj": "use the chrome devtools list console messages tool",
            "irreversible": False,
            "asked_at": 1787653930.0,
            "tool_input": {},
            "tool": "mcp__chrome-devtools__list_console_messages",
            "can_always": True,
            "tool_label": "chrome devtools list console messages",
            "server": "chrome-devtools", "can_always_server": True,
            "restorable": False,
        }],
        standing_grants=["shell", "outside"],
        server_grants=[],
        tool_grants=[],
        mode="bypassPermissions",
    )


def review() -> ReviewSlice:
    return ReviewSlice(
        active={
            "id": "rev_3", "agent": "auth-refactor",
            "files": [{"path": "vori/session.py", "kind": "diff"},
                      {"path": "docs/auth-notes.md", "kind": "document"}],
            "selection": {"path": "vori/session.py",
                          "start_line": 2917, "end_line": 2928},
            "base_version": "8ae45ee", "opened_at": 1787653900.0,
        },
        lease_paths=["vori/session.py", "docs/auth-notes.md"],
        lease_id="lease-4f9c2b7d1e",
    )


def memory_meta() -> MemoryMetaSlice:
    return MemoryMetaSlice(
        files=[
            {"name": "session.md", "kind": "session note", "lines": 184,
             "updated_at": 1787653100.0,
             "provenance": "written during sessions, one line per event"},
            {"name": "continuity.md", "kind": "continuity note", "lines": 3,
             "updated_at": 1787610000.0,
             "provenance": "composed by Ginu after the 20 Aug evening session"},
        ],
        incognito=False,
    )


def settings() -> SettingsSlice:
    return SettingsSlice(
        voice="af_heart",
        speed={"current": 1.3, "default": 1.2, "min": 0.7, "max": 1.6, "step": 0.1},
        tone="warm", verbosity="normal", diagnostics=False,
        ui={"components": False, "panels": True},
        keyboard=[
            {"keys": "ctrl-G", "action": "mute / unmute", "advertised": True},
            {"keys": "ctrl-L", "action": "cycle verbosity", "advertised": True},
            {"keys": "ctrl-P", "action": "cycle permission mode", "advertised": True},
            {"keys": "ctrl-O", "action": "cycle model", "advertised": True},
            {"keys": "ctrl-R", "action": "reset display", "advertised": True},
            {"keys": "ctrl-D", "action": "quit", "advertised": True},
            {"keys": "f4", "action": "mute toggle", "advertised": False},
        ],
        model="", worker_model="",
        adaptive={"eagerness": 0.8, "pause_floor_ms": 1240.9,
                  "pause_floor_prior_ms": 1240.9},
        # A machine whose gate was answered: reporting on, against the
        # disclosure version that was actually shown.
        reporting={"enabled": True, "disclosure_version": "1",
                   "decided_at": "2026-09-15T09:12:03Z"},
    )


def profile() -> ProfileSlice:
    return ProfileSlice(fields=[
        {"key": "name", "value": "Alex", "learned": "first run"},
        {"key": "role", "value": "software engineer", "learned": "first run"},
        {"key": "current_work", "value": "ginu — a voice orchestrator",
         "learned": "first run"},
        {"key": "timezone", "value": "America/Denver", "learned": "first run"},
        {"key": "wake_word", "value": "Ginu", "learned": "default"},
    ])


def machine() -> MachineSlice:
    return MachineSlice(
        input_device="MacBook Microphone",
        output_device="MacBook Speakers",
        device_pair="MacBook Speakers → MacBook Microphone",
        coupled=True,
        audio_health={"watchdog": "ok", "aec": "ok"},
        wakelock_reasons=["voice session", "background tasks"],
        mic_permission={"state": "granted", "hint": ""},
    )


def machine_channel() -> MachineChannelSlice:
    """D3's worked example (`machine-channel.md` §5): a stretch of ops-log
    traffic spanning a pause, so the demo server shows the since-pause
    divider and a mix of glyphs without any live session."""
    return MachineChannelSlice(
        lines=[
            {"kind": "tool", "text": "   ⟩ Read · vori/ui.py"},
            {"kind": "notice", "text": "   ✔ [token-path] finished"},
            {"kind": "device", "text": "   remote: phone connected"},
            {"kind": "held", "text": "   merged task/retry-wrapper while you were away",
             "status": "recovered"},
            {"kind": "error", "text": "   ✗ [asr-window] failed"},
        ],
        cursor=0.0,
        pause_at=1787653000.0,
    )


def agents_live() -> AgentsLiveSlice:
    """`agents()` filtered by the projection's own rule — never a second
    hand-written record that could disagree with it."""
    return AgentsLiveSlice(agents={k: v for k, v in agents().agents.items()
                                   if is_live_view(v)})


def agents_news() -> AgentsNewsSlice:
    """`agents()` through the projection's own rule, like `agents_live`."""
    rows = ((k, news_view(v)) for k, v in agents().agents.items())
    return AgentsNewsSlice(agents={k: r for k, r in rows if r is not None})


def streams() -> StreamsSlice:
    return StreamsSlice(streams=list(projects().streams))


def projects() -> ProjectsSlice:
    """Block 10p's frames, as data: one product with four artifacts, one
    project at the design stage inside it, one standalone at tasks."""
    stages = lambda **kw: {  # noqa: E731
        s: {"exists": False, "state": "not-started", "fact": "", "updated_at": 0.0}
        for s in ("research", "requirements", "design", "tasks")} | kw
    return ProjectsSlice(
        products=[{
            "slug": "billing-core", "name": "billing-core", "status": "active",
            "description": "Everything the payments team owns: capture, retries, "
                           "reconciliation, and the ledgers they write to.",
            "artifacts": [
                {"kind": "repo", "identity": "git@corp:payments/billing-core",
                 "name": "billing-core", "url": "https://github.com/payments/billing-core",
                 "description": "capture, retries, reconciliation", "promise": "watched",
                 "path": "~/code/billing-core"},
                {"kind": "repo", "identity": "git@corp:payments/ledger-writer",
                 "promise": "watched", "path": ""},
                {"kind": "pipeline", "identity": "deploy/payments-prod",
                 "promise": "status read", "path": ""},
                {"kind": "doc", "identity": "wiki/payments/capture-flow",
                 "name": "Capture flow", "promise": "fetched + diffed", "path": ""},
            ],
            "build_test": "make bootstrap · make test-fast",
            "guidelines": "One retry policy, one place to tune it.",
            "projects_open": 2, "projects": ["payments-retry-migration", "ingest-sharding"],
            "learned": {"decisions": 31, "conventions": 12, "total": 43},
            "updated_at": 1787600000.0,
        }],
        projects=[{
            "slug": "payments-retry-migration", "name": "payments retry migration",
            "product": "billing-core", "status": "active",
            "problem": "Retries double-charge when the gateway times out mid-capture. "
                       "Move retry ownership out of the workers into one idempotent queue.",
            "stage": "design", "stage_label": "design stage",
            "stages": stages(
                research={"exists": True, "state": "accepted",
                          "fact": "9 findings · 6 links", "updated_at": 1787500000.0},
                requirements={"exists": True, "state": "accepted",
                              "fact": "12 statements", "updated_at": 1787560000.0},
                design={"exists": True, "state": "drafted",
                        "fact": "drafted 2h ago · assumptions: 5, 1 challenged Δ",
                        "updated_at": 1787646800.0}),
            "tasks": {"open": 3, "done": 2, "board_open": 3},
            "learned": {"decisions": 14, "conventions": 6, "total": 20},
            "updated_at": 1787646800.0,
        }, {
            "slug": "oncall-runbook-rewrite", "name": "oncall runbook rewrite",
            "product": "", "status": "active",
            "problem": "The runbook describes the old pager rotation.",
            "stage": "tasks", "stage_label": "building",
            "stages": stages(
                research={"exists": True, "state": "accepted", "fact": "4 findings · 2 links",
                          "updated_at": 1787400000.0},
                requirements={"exists": True, "state": "accepted", "fact": "6 statements",
                              "updated_at": 1787410000.0},
                design={"exists": True, "state": "accepted", "fact": "assumptions: 2",
                        "updated_at": 1787420000.0},
                tasks={"exists": True, "state": "accepted", "fact": "tasks 9/14",
                       "updated_at": 1787640000.0}),
            "tasks": {"open": 5, "done": 9, "board_open": 2},
            "learned": {"decisions": 2, "conventions": 0, "total": 2},
            "updated_at": 1787640000.0,
        }],
        active="payments-retry-migration",
    )


def shells() -> ShellsSlice:
    return ShellsSlice(
        shells=[{
            "id": "a1b2c3d4e5f6", "name": "notes", "group": "g1", "cwd": "~/notes",
            "cmd": "zsh", "status": "running", "attached_by": [],
            "activity_at": 1787646800.0, "last_input_at": 1787646700.0,
            "cols": 120, "rows": 40, "sort_key": 0.0,
        }, {
            "id": "f6e5d4c3b2a1", "name": "build", "group": "g1", "cwd": "~/code/vori",
            "cmd": "claude", "status": "running", "attached_by": ["c-1"],
            "activity_at": 1787646900.0, "last_input_at": 1787646890.0,
            "cols": 120, "rows": 40, "sort_key": 1.0,
        }, {
            "id": "0123456789ab", "name": "api", "group": "", "cwd": "~/code/api",
            "cmd": "", "status": "dead", "attached_by": [],
            "activity_at": 1787640000.0, "last_input_at": 1787639000.0,
            "cols": 100, "rows": 30, "sort_key": 2.0,
        }],
        groups=[{"id": "g1", "name": "vori", "kind": "project",
                 "path": "~/code/vori", "sort_key": 0.0}],
        tmux={"present": True, "version": "3.7c", "hint": ""},
    )


def _row(kind: str, slug: str, name: str, use_when: str, **extra) -> dict:
    """An extension row: the twelve keys every row carries (Extensions
    design §2.9), plus that area's own display fields. `modified` is three-
    valued — None means there is no source to compare against, which is not
    the same fact as "unmodified" and never renders the same way."""
    row = {
        "kind": kind, "slug": slug, "name": name, "use_when": use_when,
        "enabled": True, "products": [], "system": False, "source": None,
        "modified": None, "update_available": False, "auto_update": "inherit",
        "updated_at": 1787640000.0,
    }
    row.update(extra)
    return row


def extensions() -> ExtensionsSlice:
    return ExtensionsSlice(
        agents=[
            _row("agent", "lead", "lead", "the hard call, the design decision",
                 system=True, tier="deep", mandate="code", tools=[], slot="hard",
                 spoken="a lead"),
            _row("agent", "reviewer", "reviewer", "check work already done",
                 system=True, tier="standard", mandate="read_only", tools=[],
                 slot="verify", spoken="a reviewer"),
            _row("agent", "migration-writer", "migration writer",
                 "writing or reviewing a database migration",
                 products=["billing-core"], tier="standard", mandate="code",
                 tools=["Read", "Edit", "Bash"], slot="standard",
                 spoken="a migration writer",
                 source={"kind": "repo", "url": "https://github.com/vori-packs/payments",
                         "revision": "a3f19c2", "origin_hash": "sha256:9c1e…",
                         "installed_at": "2026-08-30T09:12:04Z", "pack": "payments-kit"},
                 modified=True, updated_at=1787646800.0),
        ],
        skills=[
            _row("skill", "release-notes", "release notes",
                 "turning a merged range of commits into notes a human reads",
                 origin="vori", resources=[], updated_at=1787600000.0),
        ],
        triggers=[
            _row("trigger", "morning-brief", "morning brief",
                 "a standing 7am look at what moved overnight",
                 trigger_source={"kind": "schedule", "interval_s": 86400, "catch_up": True},
                 condition=None,
                 action={"kind": "task", "agent": "writeup",
                         "brief": "summarise what moved overnight"},
                 mode="watching", updated_at=1787500000.0),
            _row("trigger", "flaky-probe", "flaky probe",
                 "checks an integration that keeps timing out",
                 enabled=True,
                 trigger_source={"kind": "schedule", "interval_s": 300},
                 condition={"kind": "integration", "integration": "linear"},
                 action={"kind": "call", "verb": "ext integration probe"},
                 mode="watching", updated_at=1787500000.0),
            _row("trigger", "task-digest", "task digest",
                 "files a note whenever a diagnose task wraps up",
                 trigger_source={"kind": "task_finished", "role": "diagnose"},
                 condition={"kind": "script", "run": "scripts/summarize_task.py"},
                 action={"kind": "task", "agent": "writeup",
                         "brief": "note what the diagnose task found"},
                 mode="watching", updated_at=1787500000.0),
        ],
        integrations=[
            _row("integration", "linear", "Linear", "issues, cycles, triage",
                 connection="mcp", status="ok", last_checked_at=1787646000.0,
                 credentials=[{"key": "api_key", "hint": "a personal API key",
                               "set": True}],
                 updated_at=1787400000.0),
        ],
        workflows=[
            _row("workflow", "cut-a-release", "cut a release",
                 "shipping a version: notes, tag, announcement",
                 steps=7, updated_at=1787300000.0),
        ],
        surfaces=[
            _row("surface", "run-summary", "run summary",
                 "reporting what a long job did, at a glance",
                 inputs=["title", "rows"], used=12, problems=[],
                 updated_at=1787200000.0),
        ],
        vocabulary={
            "entries": [
                _row("vocab", "vori", "vori", "", written="vori", spoken="vor-ee",
                     hear=["vory", "vorey", "wori", "warri", "vari"], bias=1.0,
                     priority=5, note="Whisper has never heard the word — this "
                     "is the worked example every fresh vault ships with.",
                     warnings=[]),
                _row("vocab", "backchannel", "backchannel", "", written="backchannel",
                     spoken="back-channel", hear=["back channel", "backchanel"],
                     bias=1.0, priority=3, note="", warnings=[]),
                _row("vocab", "kokoro", "kokoro", "", written="Kokoro", spoken="ko-koh-roh",
                     hear=["cocoro", "coco row"], bias=1.0, priority=4, note="",
                     warnings=[]),
                _row("vocab", "whisper-model", "whisper", "", written="Whisper",
                     spoken="whisper", hear=["wisper"], bias=0.6, priority=9,
                     note="", warnings=["'whisper' is a common English word — "
                     "every time it is heard it will be corrected, not just "
                     "when it means this entry. Consider narrowing it."]),
            ],
            "in_prompt": 11, "budget_chars": 600, "used_chars": 431, "dropped": 3,
        },
        packs=[{"slug": "payments-kit", "name": "payments kit",
                "url": "https://github.com/vori-packs/payments",
                "revision": "a3f19c2", "items": 6,
                "installed_at": "2026-08-30T09:12:04Z"}],
        counts={"agent": 3, "skill": 1, "trigger": 1, "integration": 1,
                "workflow": 1, "surface": 1, "vocab": 14, "index_chars": 2140},
        policy={"auto_update": "off", "auto_migrate": True,
                "check_interval_s": 86400, "check_on_startup": True,
                "last_check_at": 1787640000.0, "next_check_at": 1787726400.0,
                "updatable": 1, "modified": 1, "schema_version": 1,
                "unmigrated": 0},
    )


def ext_activity() -> ExtActivitySlice:
    return ExtActivitySlice(
        triggers=[
            {"slug": "morning-brief", "status": "watching",
             "next_due_at": 1787688000.0, "last_fired_at": 1787601600.0,
             "last_outcome": "ok", "last_error": "",
             "consecutive_errors": 0, "current_interval_s": 86400},
            {"slug": "flaky-probe", "status": "error",
             "next_due_at": 1787640600.0, "last_fired_at": 1787640300.0,
             "last_outcome": "error", "last_error": "integration probe timed out",
             "consecutive_errors": 4, "current_interval_s": 2400},
        ],
        runs=[{"id": "r-8c21", "workflow": "cut-a-release", "status": "running",
               "step": 4, "steps": 7, "step_name": "write the notes",
               "started_at": 1787646000.0, "resumable": True}],
        awaiting={"run": "r-8c21", "step": "publish the tag",
                  "question": "tag this v2.4.0?", "since": 1787646700.0},
        pending_install={},
        probing=["linear"],
        hooks_wired=True,
    )


def notices() -> NoticesSlice:
    """Two live notices, one of them an outage — the states the panel card
    and the banner exist for. `ends` is far out so a fixture never
    expires under a test that reads the clock."""
    return NoticesSlice(
        items=[
            {"id": "2026-10-06-relay-load", "severity": "outage",
             "title": "Phone connections are down",
             "body": "The relay is overloaded. Desktop use is unaffected.",
             "starts": "2026-10-06T18:00:00Z", "ends": "2099-01-01T00:00:00Z",
             "url": f"{brand.SITE_ORIGIN}/status"},
            {"id": "2026-10-06-maintenance", "severity": "info",
             "title": "Planned maintenance tonight",
             "body": "Sign-in may be unavailable for about ten minutes.",
             "starts": "2026-10-06T18:00:00Z", "ends": "2099-01-02T00:00:00Z"},
        ],
        dismissed=[],
        checked_at="2026-10-06T18:05:00Z",
    )


def updates() -> UpdatesSlice:
    """A found-but-not-yet-taken update — the state the chip exists for.
    The notes are the design's own worked example (§3.2), so the markdown
    a renderer is held to here is the markdown a real release ships."""
    return UpdatesSlice(
        current="0.1.0",
        latest="0.2.0",
        available=True,
        notes="### Fixed\n\n- The microphone no longer stays open after you "
              "close the window.\n\n### Changed\n\n- Tasks you have already "
              "seen stop re-announcing themselves.\n\nNothing to do — your "
              "settings, vault and downloaded models are untouched.",
        pub_date="2026-09-22T09:14:03Z",
        size=806115220,
        min_os="14.0",
        checked_at="2026-09-22T09:31:00Z",
        check_error=None,
        dismissed="",
        auto_update=False,
        stage="idle",
        stage_error=None,
    )


def account() -> AccountSlice:
    """Signed in, reachable, two doors — §5's own two worked lines, one with
    an address and one without, because the second is the case the row draws
    as a chip rather than a warning (§2.5, ID-4)."""
    return AccountSlice(
        signed_in=True,
        reachable=True,
        doors=[
            {"door": "google", "email": "alex@example.com"},
            {"door": "github", "email": None},
        ],
        name="Alex Example",
        picture="https://lh3.googleusercontent.com/a/example",
    )


def avatar() -> AvatarSlice:
    """A preset chosen — the photo itself never rides this slice (see
    `AvatarSlice`'s own docstring for why)."""
    return AvatarSlice(choice="preset", preset_id="ember")


def ide() -> IdeSlice:
    """One folder, two tabs: one mid-edit with a linked edit line, one parked."""
    return IdeSlice(tabs={
        "vscode-app-1": {
            "id": "vscode-app-1", "label": "vscode-app-1",
            "folder": "/Users/alex/code/app", "title": "parser fix",
            "status": "running", "connected": True,
            "touching": ["/Users/alex/code/app/src/a.ts"], "model": "auto",
            "opened_at": 1790000000.0,
            "lines": [
                {"kind": "you", "text": "fix the parser"},
                {"kind": "tool", "text": "✎ src/a.ts  +3 −1",
                 "path": "/Users/alex/code/app/src/a.ts", "line": 42},
            ]},
        "vscode-app-2": {
            "id": "vscode-app-2", "label": "vscode-app-2",
            "folder": "/Users/alex/code/app", "title": "vscode-app-2",
            "status": "parked", "connected": False, "touching": [],
            "model": "auto", "opened_at": 1790000100.0, "lines": []},
    })


ALL = {
    "session": session, "conversation": conversation, "agents": agents,
    "agents_live": agents_live, "agents_news": agents_news,
    "ide": ide,
    "attention": attention, "permissions": permissions, "review": review,
    "memory_meta": memory_meta, "settings": settings, "profile": profile,
    "machine": machine, "machine_channel": machine_channel,
    "projects": projects, "streams": streams, "shells": shells,
    "extensions": extensions, "ext_activity": ext_activity,
    "updates": updates,
    "notices": notices,
    "account": account,
    "avatar": avatar,
}
