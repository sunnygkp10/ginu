/**
 * Hand-written mirror of `vori/state/schema.py` (SCHEMA_VERSION 1) and the
 * nested shapes documented in `vori/state/fixtures.py`.
 * schema.py is plain dataclasses whose nested fields are untyped dicts/lists,
 * so mechanical generation would emit `any` for everything a client renders.
 * Instead this file is authored by hand and `vori-types/generate.py --check`
 * fails the build whenever a slice or a top-level field exists in schema.py
 * but not here (or here but not there).
 *
 * Fields marked `redact=True` or `clock="mono"` in schema.py never serialize
 * and are deliberately absent here (session.pairing, review.lease_id).
 */

// -- enums -------------------------------------------------------------------

export type SessionMode = 'normal' | 'incognito' | 'walking';
export type Activity =
  | 'listening' | 'hearing' | 'thinking' | 'tool' | 'speaking' | 'muted'
  | 'paused';
export type Transport = 'local' | 'remote';
export type Tone = 'warm' | 'professional' | 'eager';
export type AgentStatus =
  | 'queued' | 'spawned' | 'running' | 'blocked'
  | 'finished' | 'failed' | 'cancelled' | 'done'
  // a VS Code chat tab: `idle` between turns, `parked` with its process
  // stopped (both are open; neither is ever a verdict)
  | 'idle' | 'parked'
  | (string & {});

export type SliceName =
  | 'session' | 'conversation' | 'agents' | 'attention' | 'permissions'
  | 'review' | 'memory_meta' | 'settings' | 'profile' | 'machine'
  | 'machine_channel' | 'projects'
  | 'shells' | 'extensions' | 'ext_activity' | 'updates' | 'notices' | 'account'
  | 'ide' | 'agents_live' | 'agents_news' | 'streams';

// -- kind constants (mirrored from vori/ui.py KIND_CHANNEL) ----------------

const CONVERSATION = 'conversation';
const MACHINE = 'machine';

// Conversation kinds — the minutes.
const KIND_YOU = 'you';                    // the user's turn
const KIND_CLAUDE = 'claude';              // vori's sentences
const KIND_RULE = 'rule';                  // the turn rule, `────`
const KIND_HEADER = 'header';              // vori's turn header, `▌ ◒‿◒ vori`
const KIND_MARK = 'mark';                  // pause/resume, mode switch, barge-in, presence
const KIND_COMPONENT = 'component';        // a card vori put in front of the user on purpose
// Resume design — three
// boot-time marks, each with its own kind because the divider's rules and
// day/time are drawn from `at`, which no other mark row carries.
const KIND_RESUMED = 'resumed';            // "Picked up where we left off."
const KIND_DIVIDER = 'divider';            // "New conversation"
const KIND_UNANSWERED = 'unanswered';      // the user's last message before the gap got no reply
const KIND_TOUR = 'tour';                  // a guided tour's lead, said verbatim — tour narration

// Machine kinds — the ops log.
const KIND_NOTICE = 'notice';              // task/worker/permission/review/swap news
const KIND_TOOL = 'tool';                  // one row per tool use, bundle heads
const KIND_GATE = 'gate';                  // utterance-gate drops, diagnostics
const KIND_DEVICE = 'device';              // audio, devices, remote peers
const KIND_COMMAND = 'command';            // slash-command output
const KIND_HELD = 'held';                  // a sentence vori held instead of speaking
const KIND_ERROR = 'error';                // severity, on its own path
const KIND_DIFF_ADD = 'diff.add';
const KIND_DIFF_REMOVE = 'diff.remove';

// The one table. Mirrored verbatim from vori/ui.py KIND_CHANNEL; kind names
// are the wire contract between Python and TypeScript, so renaming one is a change.
export const KIND_CHANNEL: Record<string, string> = {
  [KIND_YOU]: CONVERSATION,
  [KIND_CLAUDE]: CONVERSATION,
  [KIND_RULE]: CONVERSATION,
  [KIND_HEADER]: CONVERSATION,
  [KIND_MARK]: CONVERSATION,
  [KIND_COMPONENT]: CONVERSATION,
  [KIND_RESUMED]: CONVERSATION,
  [KIND_DIVIDER]: CONVERSATION,
  [KIND_UNANSWERED]: CONVERSATION,
  [KIND_TOUR]: CONVERSATION,
  [KIND_NOTICE]: MACHINE,
  [KIND_TOOL]: MACHINE,
  [KIND_GATE]: MACHINE,
  [KIND_DEVICE]: MACHINE,
  [KIND_COMMAND]: MACHINE,
  [KIND_HELD]: MACHINE,
  [KIND_ERROR]: MACHINE,
  [KIND_DIFF_ADD]: MACHINE,
  [KIND_DIFF_REMOVE]: MACHINE,
};

// The one exception: empty string maps to conversation for legacy compatibility.
// Kept out of KIND_CHANNEL so the mirrored table stays a clean set of names.
const _LEGACY_CHANNEL: Record<string, string> = { '': CONVERSATION };

export function channelOf(kind: string): string {
  const channel = KIND_CHANNEL[kind];
  if (channel !== undefined) {
    return channel;
  }
  return _LEGACY_CHANNEL[kind] || MACHINE;
}

// -- slices ------------------------------------------------------------------

/** relay design §5.5: the union of the relay's local and external health
 *  checks. `reason` is set only when `state === 'degraded'`. Optional on
 *  `RemoteState` — an older backend simply omits it (guarded read, the
 *  standing rule that the UI and Python version independently). */
export interface RelayHealth {
  state: 'ok' | 'degraded' | 'unchecked';
  reason: string | null;
}

/** remote-state-transport design §10, build L10: the Mac sender's own
 *  `report()`, republished once a second — what backs ConnBadge's "link
 *  slow" text. Optional on `RemoteState` — an older backend never sends
 *  it (guarded read, same posture as `relay_health`). */
export interface RemoteLink {
  pair: 'direct' | 'relay';
  kbps: number;
  queued: number;
  /** queued tier-1/2 bytes divided by the current rate — how far behind
   *  the link is, in seconds, not how much is queued off-screen. */
  behind_s: number;
}

export interface RemoteState {
  state: string;
  capability: string;
  remaining_s: number;
  relay_health?: RelayHealth;
  link?: RemoteLink;
  [k: string]: unknown;
}

/** `session.player` (vori/pages/player.py `RecordingPlayer.snapshot`).
 *  `t0` is the recording time at which the sentence now playing started;
 *  `t` is exact whenever state is not "playing". `seq` moves on every
 *  publish. */
export interface PlayerSlot {
  id: string;
  version: number;
  state: 'idle' | 'playing' | 'paused' | 'interrupted' | 'ended';
  reason: string;
  i: number;
  t0: number;
  t: number;
  duration: number;
  chapter: string;
  seq: number;
}

/** `session.tour` (vori/tours.py `Tours.slot`). `seq` moves on every
 *  server-side change, so a client applies each exactly once; `nonce`
 *  names one run of one tour. */
export interface TourSlot {
  active: boolean;
  id?: string;
  nonce?: string;
  step?: number;
  seq?: number;
  /** tour id (or 'whats-new') → the version it was last seen at */
  seen?: Record<string, string>;
  first_run_declined?: boolean;
  /** the first-run card may show: not seen, not declined */
  offer?: boolean;
}

export interface SessionSlice {
  /** the brain's availability when it could not start — `{}` while healthy,
   *  `{status: 'unavailable', error}` otherwise (graceful-failure audit G1).
   *  Absent from an older engine. */
  brain?: { status?: string; error?: string; [k: string]: unknown };
  /** input health — `{input: 'dead', workers}` when a message went
   *  unanswered for 10 s and an input worker had died (zombiefix). `{}` while
   *  healthy; absent from an older engine. */
  health?: { input?: string; workers?: string[]; [k: string]: unknown };
  mode: SessionMode;
  /** the mode, which is a read of `speaker_muted` and nothing else
   *  (modeone): speaker on → 'voice', speaker off → 'text'.
   *  The two fields cannot disagree, because the server derives this one
   *  from the other. Render whichever reads better; never treat a
   *  difference between them as information. */
  mic_attention: 'voice' | 'text';
  incognito: boolean;
  activity: Activity;
  activity_detail: string;
  transport: Transport;
  remote: RemoteState;
  started_at: number;
  duration_s: number;
  model: string;
  permission_mode: string;
  cpu_pct: number;
  mem_pct: number;
  /** GPU utilisation %, macOS only. Optional/null: absent from an older
   *  backend, null where it can't be read — the overview hides the row. */
  gpu_pct?: number | null;
  speaker_muted: boolean;
  /** the mic gate: true when ordinary speech does NOT become a turn right
   *  now, whatever the mode. The microphone is INDEPENDENT of the mode —
   *  the user can dictate into a muted speaker, and type at a live one — so this
   *  is a genuinely separate fact and never derivable from
   *  `mic_attention`/`speaker_muted`. Optional: absent from a backend
   *  older than mutefix, where the old derivation is still
   *  the best answer available. */
  mic_muted?: boolean;
  /** who closed the mic or the speaker (mutenudge): '' nobody,
   *  'user' the user did — any button, key, command or boot flag — 'auto' the
   *  system did (the absence park). A client makes a sound ONLY for
   *  'auto'. Optional: absent from an older engine, read as ''. */
  mute_by?: '' | 'user' | 'auto';
  /** bumped once per automatic mute when the user's voice has gone on into it for
   *  a few seconds; the phone plays one nudge per increase. */
  muted_speech_nudge?: number;
  /** 2: the manual pause — its own switch, never
   *  derived from mic_attention or speaker_muted. Optional: absent from
   *  servers older than the pause build. */
  paused?: boolean;
  /** wall time the pause began, 0 when not paused */
  paused_since?: number;
  /** home brief: true until the first door opens the session */
  landing?: boolean;
  /** the written greeting the landing page paints, from disk */
  greeting?: { heading: string; body: string };
  /** guided tours: the one tour slot the
   *  browser's tour engine adopts, plus `tours.seen` from the vault's
   *  settings. Optional: absent from an engine older than tours. */
  tour?: TourSlot;
  /** recorded explainer (htmlpad design 14.3): the Mac player's state.
   *  Absent until a recording is loaded. */
  player?: PlayerSlot;
  /** storage spec §13; empty until a vault-backed session populates it.
   *  `unavailable` + `error` (memory §4/step 13) means the vault boot
   *  failed this session — e.g. the lock is held by another vori — and
   *  there is no memory backend at all, not a degraded one. */
  vault: {
    head?: string;
    schema?: number;
    status?: 'ok' | 'recovered' | 'needs_attention' | 'unavailable';
    last_commit_at?: string;
    error?: string;
  };
  /** browser-audio design.md §3.3, Step 4a. Optional: absent from a
   *  backend older than this build (frontend-must-tolerate-old-backend) —
   *  the Machine panel falls back to the native-path reading it already
   *  had. `client: 'ready'` under the browser backend means the page has
   *  reached its own 'ready' state AND a mic frame has arrived recently;
   *  a page that resolved a silent track reads 'none' here, on purpose. */
  audio?: {
    backend: 'native' | 'browser';
    client: 'none' | 'ready';
    posture: 'speakers' | 'earphones' | 'unknown';
    engine: 'webkit' | 'chromium' | 'gtk' | 'unknown';
  };
  /** onboarding design §1.4 — which first-run screen is live, answered
   *  from the machine-local first-run record. `step` is '' once the first
   *  run is over, and the page renders home. Optional: a backend older
   *  than onboarding sends nothing here and the page shows home as it
   *  always did (frontend-must-tolerate-old-backend). */
  onboarding?: {
    step: '' | 'gate' | 'prereqs' | 'engine' | 'import' | 'finish' | (string & {});
    steps: Record<string, 'pending' | 'done' | 'skipped' | (string & {})>;
    prereqs: Array<{
      id: string;
      label: string;
      ok: boolean;
      version: string;
      required_for: string;
      blocks_text: boolean;
      /** the sentence explaining what's missing, for display */
      hint: string;
      /** empty when ok; otherwise the bare command Copy puts on the
       *  clipboard — a shell/PowerShell line that runs as pasted, never
       *  `hint`'s prose (a full sentence, pasted into a terminal, is just
       *  a syntax error). */
      command: string;
      absent_here: string;
      /** Only git is not optional — it is the one row that turns memory
       *  off, so it is the only one Continue may not let through missing.
       *  tmux and a CLI are optional: missing just turns off a section. */
      optional: boolean;
      /** Whether this screen can run an automatic install for this row on
       *  this machine right now (Windows: winget for git, the CLI's own
       *  installer always) — never true on mac/Linux. */
      installable: boolean;
      /** The CLI row's third state: installed and driveable, but not
       *  confirmed signed in — "unknown" auth counts as this too. A Sign
       *  In button (`cli_login`), not an Install one. Always false for
       *  git/tmux. */
      needs_sign_in: boolean;
      /** Which `cli_discovery` id a Sign In button sends to `cli_login`
       *  when `needs_sign_in` is true; "" otherwise. */
      sign_in_target: string;
      /** The `"cli"` row only (macprereq): one card per `cli_discovery`
       *  entry, each with its own install/sign-in state — a screen renders
       *  these instead of this row's own hint/command/installable/
       *  needs_sign_in/sign_in_target, which the backend no longer fills
       *  for this row. Optional: a backend older than macprereq sends no
       *  `clis` key at all, and a screen falls back to the row-level
       *  fields above exactly as it always did
       *  (frontend-must-tolerate-old-backend). */
      clis?: Array<{
        id: string; label: string; driveable: boolean; installed: boolean;
        has_login: boolean; auth: string; version: string; reason: string;
        ready: boolean; installable: boolean;
      }>;
    }>;
    clis: Array<Record<string, unknown>>;
    engine: string;
    /** just enough for Settings › Data's Agreement row (§12.2) — never
     *  the hash, which a screen has no use for */
    agreement: { version: string; accepted_at: string };
    /** the last scan (§9.1). `groups` is by CLI then scope, each carrying
     *  its own items; `missing` names folders that were asked for and are
     *  not directories, so a typed path that scanned nothing says why. */
    scan: {
      state: 'idle' | 'running' | 'done' | 'error' | (string & {});
      groups: Array<{
        key: string; cli: string; scope: string; label: string;
        count: number;
        items: Array<{
          id: string; cli: string; scope: string; kind: string;
          path: string; rel: string; title: string;
          bytes: number; sha256: string; project_hint: string;
          status: 'new' | 'imported' | 'changed' | 'blocked' | (string & {});
          blocked_reason: string;
          /** the vault path this item would land at — shown before the
           *  import, and the path the import actually writes */
          destination: string;
        }>;
      }>;
      roots: string[];
      missing?: string[];
      error?: string;
    };
    /** the running import (§9.4). `errors` names every item that did not
     *  land and why; a group refused by the secret lint fails that group
     *  alone and the others still arrive. */
    import: {
      state: 'idle' | 'running' | 'done' | 'error' | (string & {});
      done: number;
      total: number;
      errors: Array<{ id: string; why: string }>;
      ref?: string;
      written?: number;
    };
    /** every import this machine has run, newest last — the list Settings
     *  › Data offers a Revert against (§9.6). The notes carry the
     *  provenance; this is an index for a screen. */
    imports?: string[];
    /** the one running (or last-finished) `onboarding_install` — which
     *  row and a plain reason on failure. Optional: an older backend
     *  sends nothing here and the row just has no Install button. */
    install?: {
      id: string;
      state: 'idle' | 'running' | 'done' | 'error' | (string & {});
      error: string;
    };
  };
  /** app-owns-session step 1 / D7: the socket gates the app, this gates
   *  voice. Read it as `models_ready === true`, never bare — an older
   *  backend omits it and `undefined` must not read as "not ready
   *  forever" on a screen that waits for it. */
  models_ready?: boolean;
  /** model weight downloads (ON-9). `stage` walks idle → downloading →
   *  ready, or lands on 'error' with a one-line `error`; text mode is
   *  unaffected throughout. Optional, same reason. */
  weights?: {
    stage: 'idle' | 'downloading' | 'ready' | 'error' | (string & {});
    file: string;
    done: number;
    total: number;
    eta_s: number;
    total_bytes: number;
    error: string;
  };
  /** `session.py:_publish_ears_unavailable` — same shape as `vault` above,
   *  for the same reason: a box with no working input device (no default
   *  device, a bare PortAudioError) still deserves an on-screen reason
   *  rather than a silently mic-less session. Absent when the mic loaded
   *  fine, and absent (never `'unavailable'`) on a session that never
   *  tried to load one at all — a deliberate `--no-ears`/text-mode run is
   *  not a failure and says nothing here. */
  ears?: {
    status: 'unavailable' | (string & {});
    error: string;
  };
  /** `session.py:_publish_voice_unavailable` — `ears`'s sibling for the
   *  output leg: no TTS backend loaded. Absent when the mouth loaded fine.
   *  Typed messages and the transcript are unaffected either way — a
   *  reply routes to the screen instead of the speaker the moment
   *  `Mouth.delivery_fault()` says the speaker isn't there. */
  mouth?: {
    status: 'unavailable' | (string & {});
    error: string;
  };
}

export type LineKind =
  | 'you' | 'claude' | 'rule' | 'header' | 'mark' | 'component'
  | 'resumed' | 'divider' | 'unanswered' | 'tour'
  | 'notice' | 'tool' | 'gate' | 'device' | 'command' | 'held' | 'error'
  | 'diff.add' | 'diff.remove'
  | (string & {});

export interface ConversationLine {
  kind: LineKind;
  text: string;
  /** the raw registry object riding alongside a rendered component line —
   *  the rich form; `text` stays the plain degradation target */
  component?: Component;
  /** set when this line was written while the turn was being READ rather
   *  than heard (text mode, or the dead-speaker fallback) — `text` then
   *  carries the model's markdown as written, not the spoken-register
   *  prose `speakable()` produces. Absent (old server, or a genuinely
   *  spoken line) means the client's existing sentence-joined paragraph
   *  rendering applies unchanged. */
  markdown?: boolean;
  /** resume design §4.1: the real wall-clock moment a `resumed`/`divider`
   *  row seeded from history actually happened, not client receive time.
   *  Absent for every other kind, and for an old server. */
  at?: number;
  /** absolute path of the file this line is about — set on an edit line, so
   *  a client can offer a link. Absent on every other line, and from an
   *  older engine; the client must never guess one from the text. */
  path?: string;
  /** 1-based line in `path` the edit begins at (the first hunk's
   *  `newStart`). Absent when unknown — open the file without a selection. */
  line?: number;
  /** a `subagent` line's body: what the sub-agent was asked and what it
   *  came back with. Absent on every other line; the line itself is the
   *  one-line summary and is all a client must show. */
  detail?: string;
  /** a VS Code tab's `you` line that came by voice through the router
   *  ("you (spoken)"). Absent on a typed line and on every other line. */
  via?: 'voice';
  /** a spoken line taken back by "no, that was for vori". */
  withdrawn?: boolean;
  /** resume design §4.3: the log's own turn index, stamped (best-effort,
   *  retroactively) onto the `you`/`header` line that opened a logged
   *  turn — the same number `conversation.history`'s matching row carries
   *  as `seq`. The exact seam between a fetched history page and the live
   *  tail: a turn whose opening line already carries this MUST NOT also
   *  be rendered from history. Absent on every other line (a `claude`
   *  sentence, a mark, anything an old server sends, or a turn that never
   *  reached the log at all — an override, a quiet-request ack). */
  seq?: number;
}

export interface Speaking {
  text?: string;
  cues?: unknown[];
  spoken_chars?: number;
  /** htmlpad §4.4: a per-session sentence serial, so "a new sentence" can be
   *  told from "the same sentence re-published". Absent from an old server. */
  n?: number;
  /** htmlpad §4.4: where the page moves while this sentence plays —
   *  `[seconds, anchor id]` pairs on the same clock as `cues`. Present only
   *  when the sentence carries a marker. */
  marks?: [number, string][];
}

/** resume design §7.5: shape only, snapshot-safe — no words, so it stays
 *  outside the snapshotter's content exclusion. */
export interface ConversationMeta {
  id: string;
  started_at: number;
  resumed_at: number;
  previous: {
    id: string;
    started_at: number;
    ended_at: number;
    ended_how: string;
  } | null;
}

export interface ConversationSlice {
  lines: ConversationLine[];
  pending: string[];
  speaking: Speaking;
  partial: string;
  turn_active: boolean;
  turn_tools: string[];
  turn_count: number;
  /** Optional: an engine older than resume T5 never sends it, and the
   *  client must tolerate an old backend. */
  conversation?: ConversationMeta;
}

/** TaskRecord as the agents slice carries it (vori/workers.py `_record_view`):
 *  every persisted TaskRecord field, plus `task` (trimmed prompt), trimmed
 *  `result`, and the bounded `tail`. */
export interface AgentRecord {
  label: string;
  /** `'ide'` for a VS Code chat tab; empty or absent for a lane */
  kind?: string;
  /** the folder a tab works in; empty for a lane, whose tree is
   *  `worktree_path` */
  workdir?: string;
  /** `ide:<tab id>` on a lane a VS Code chat tab spawned; empty otherwise.
   *  The tab id still resolves after the tab closes. */
  origin?: string;
  /** why the process went away without a verdict (`shutdown`, `reboot`,
   *  `crash`) and when; cleared again on resume */
  interrupted_by?: string;
  interrupted_at?: number;
  /** set while the lane is waiting out an engine's usage limit (status
   *  `parked`): why, and the epoch seconds the watcher expects it to clear.
   *  Both empty/0 the moment the lane is resumed. */
  paused_reason?: string;
  resume_at?: number;
  /** lane reuse: how many times a follow-up `send` reopened this lane after
   *  it finished, and when the last one did */
  resumed_count?: number;
  resumed_at?: number;
  /** lane reuse, computed by the server: the epoch a follow-up stops
   *  reopening this finished lane; 0 or absent when it cannot */
  resumable_until?: number;
  /** short human-readable name written AT SPAWN; empty on
   *  older records — display falls back to the label */
  title?: string;
  status: AgentStatus;
  /** work-queue fields: executor is "me" (a reminder) or a
   *  role; queue order = priority band → sort_key → queued_at */
  executor?: string;
  priority?: 'low' | 'normal' | 'high';
  queued_at?: number;
  sort_key?: number;
  source?: string;
  due?: string;
  /** task-core step 1: the id of the `tasks.md` checkbox line this task
   *  was minted from — the trailing Obsidian block reference, minted once
   *  and never rewritten, so the prose ahead of it can be reworded and the
   *  binding still holds (decision 0035). Empty is legal: a plain
   *  reminder, a task filed with no project, or a record older than the
   *  field that the backfill could not resolve. */
  task_line_id?: string;
  /** SERVER-RESOLVED AT THE WIRE BOUNDARY, not a stored field: which
   *  project's `tasks.md` holds `task_line_id`, worked out by
   *  `vori/workers.py` `_record_view` against the live vault at push time.
   *  `''` when it does not resolve — a record with no id, an id whose
   *  project was deleted, or an id found in two projects' files. There is
   *  no TaskRecord field behind this, by design: the browser has no
   *  `tasks.md` and is given the answer rather than the means to derive it
   *  (unified-state §1.2c). `TaskRecord.project` is gone (Phase 6); this
   *  is the only project a task record carries on the wire. */
  project_slug?: string;
  /** finished ≠ acknowledged (board brief part 4): 0/absent until a user
   *  action — opening the detail, retiring the notification — sets it */
  seen_at?: number;
  /** `<label>@<spawned_at>` — the archive's run id, stamped at spawn so
   *  a finished task deep-links straight to its log */
  run_id?: string;
  task: string;
  result: string;
  tail: string[];
  session_id: string;
  schema_version: number;
  pid: number;
  base_branch: string;
  base_commit: string;
  branch: string;
  head_commit: string;
  dirty_files: number;
  commits: number;
  harvest_note: string;
  /** did this finished task's work reach the integration branch
   *  (vori/delivery.py): "merged" | "unmerged" | "empty" |
   *  "unknown". "unmerged" is the only value that means something is
   *  genuinely owed; "unknown" is deliberately silent, so an absent or
   *  unrecognised value must never be read as a stranded branch */
  delivery?: string;
  /** the sentence saying where that verdict came from — shown in the
   *  detail, so the state is never a bare claim */
  delivery_note?: string;
  /** the verdict's own clock; a re-check does not bump `updated_at` */
  delivery_at?: number;
  /** the target branch that proved a "merged" verdict: an integration branch
   *  (main) or the lane's base/release branch. "" for every other state */
  delivery_branch?: string;
  /** the one status word, decided on the server (`tasks.outcome`): queued |
   *  running | paused | blocked | awaiting_review | merged_release |
   *  merged_main | no_changes | finished | failed | cancelled | orphaned |
   *  done. Show it; never re-derive it from status + delivery */
  outcome?: string;
  /** how many comments the task carries; the thread is `task.comments` */
  comment_count?: number;
  /** a tag, never a place: the janitor's guess or the user's choice */
  category?: string;
  /** who set it: `auto` (the janitor) or `user` (never overwritten) */
  category_by?: string;
  /** when the janitor last looked at this task for a category, tagged or
   *  not — epoch seconds; 0/absent when it never has */
  category_checked_at?: number;
  /** the repository resolved at harvest, while the worktree still existed
   *  (vori-server lanes run outside the spawn repo) — how a stranded
   *  branch stays checkable after the janitor reaps the worktree */
  repo?: string;
  /** placement written as fact at spawn (workspace-boundaries design §2.6):
   *  "repo" | "desk" */
  store?: string;
  /** which binding rule chose the store placement */
  store_source?: string;
  /** scope locating the lane inside the store */
  scope?: string;
  /** workdir_rel locating the lane inside the store */
  workdir_rel?: string;
  /** remote-style id for the repository */
  repo_identity?: string;
  /** short name shown on cards */
  repo_display?: string;
  /** linked repo a desk lane may READ */
  reference_repo?: string;
  /** placement input: a project slug that binds where the lane runs without
   *  claiming a tasks.md line (a workflow step's or trigger's `project`) */
  place_project?: string;
  /** placement input: `--product` as given */
  place_product?: string;
  /** placement input: `--store` as given ("repo" | "desk" | "") */
  place_store?: string;
  /** placement input: `--repo` as given (an absolute path) */
  place_repo?: string;
  transcript_path: string;
  worktree_path: string;
  spawned_at: number;
  updated_at: number;
  blocked_since: number;
  question: string;
  /** while RUNNING: what Ginu is judging a permission for (permission
   *  modes §3.4); "" otherwise. Not BLOCKED — nobody is waiting on you. */
  checking?: string;
  /** the answers a "which repo?" placement question takes (workspace-
   *  boundaries C2); set only while a spawn is blocked on it, with no process */
  question_options?: string[];
  dependents: number;
  irreversible_pending: boolean;
  summary: string;
  tool_uses: number;
  model: string;
  /** the reasoning effort that goes with `model` where the platform has the
   *  axis (a VS Code tab picks a `(model, effort)` pair); empty = none sent */
  effort?: string;
  /** user turns this record has had (VS Code tab platform is fixed once above zero) */
  ide_turns?: number;
  role: string;
  /** the resolved agent's own slug (A1) — a binding that already exists,
   *  not the seed word in `role`; empty on unresolved/legacy records */
  agent?: string;
  /** per-task engine selection (dualstack): which CLI this run is
   *  actually on, resolved once at spawn from Settings > Engine > Workers
   *  (or the `--engine` override) and persisted so a restart resumes the
   *  same bridge. Empty on a QUEUED record — nothing has spawned yet. */
  platform?: string;
  /** the explicit `--engine`/`--platform` a spawn or queue asked for; empty
   *  means "follow the Workers setting". Shown even before spawn, on a
   *  queued record — it's the ask, visible before there's a run to answer it. */
  platform_override?: string;
  /** set only when `platform` is NOT what was asked for (the override or
   *  the Workers setting named something unavailable) — so a silent
   *  Codex→Claude degrade is impossible to miss. */
  platform_fallback?: string;
  /** the model id an agent's own override chose (vori/agent_models.py),
   *  resolved once at spawn; absent when the tier decided, as before */
  agent_model?: string;
  narrate: boolean;
  /** the attention queue's one door out:
   *  0/absent until `attention close`, which requires `closed_note` */
  closed_at?: number;
  closed_note?: string;
  /** the worker's own "something to act on" line, parsed beside NEWS: —
   *  ranks the attention queue, never filters admission to it */
  follow_up?: string;
  /** the engine whose login stopped this lane (`vori/loginwatch.py`); empty
   *  once the lane is started again */
  login_hold?: string;
  /** SERVER-RESOLVED AT THE WIRE BOUNDARY (`tasks.needs_you`, stamped by
   *  `_record_view`): a person is owed here — blocked, failed/orphaned, or
   *  a finish that left a FOLLOW-UP or uncommitted files. The bell admits
   *  a task record on this alone; absent (an older backend) reads as false,
   *  so a routine finish can never reach it. */
  needs_you?: boolean;
  /** how many trigger hops filed this task; 0 for anything not trigger-filed */
  chain_depth?: number;
  /** session continuity: when the task
   *  transitioned to its terminal done state; 0 means unset */
  done_at?: number;
  /** session continuity: when its result was witnessed; 0 means unset */
  reported_at?: number;
  /** unified-state R9: WHEN the status became terminal — any terminal, so a
   *  cancel and a failure both have one and `status` is what says which.
   *  Distinct from `done_at`, which is the reaper's proof of delivery and
   *  is set on far fewer records. 0/absent means NO TIME, and readers must
   *  render it as that — never the epoch, never `updated_at`. There is no
   *  backfill: every record already terminal before this shipped carries 0
   *  forever, because no honest source for their real end time exists.
   *  `terminal_at || done_at` is the documented best-available fallback. */
  terminal_at?: number;
  /** unified-state R9: `janitor.done_event` has run for this record. Its
   *  run-once guard and nothing else's; `done_at` still means the reaper
   *  proved delivery and cleaned up. Not a clock anyone displays. */
  reaped_at?: number;
  /** which stream owns this task (session-continuity §C) */
  stream?: string;
  /** how the stream got there: "default" if unspecified at spawn, "explicit"
   *  if `--stream` was used, "" if predates this feature */
  stream_source?: string;
  [k: string]: unknown;
}

export interface ScratchpadSlot {
  /** occupant tag; absent on legacy servers (agent implied by `agent`) */
  kind?: 'agent' | 'component';
  agent?: string;
  /** the rich component object, when kind === 'component' */
  component?: Component;
  opened_at?: number;
  /** htmlpad §4.4: where the voice has taken the page on screen. Present
   *  only while `component` is that page; absent from an old server. */
  page?: PagePosition;
}

/** `scratchpad.page` (htmlpad §4.4), held by the Mac. `at` is the anchor
 *  the explanation has reached (null before the first marker); `status`
 *  `frozen` means the voice was cut off there. */
export interface PagePosition {
  id: string;
  version: number;
  title: string;
  at: string | null;
  step: number;
  steps: number;
  status: 'idle' | 'live' | 'frozen' | 'done';
  /** htmlpad §6.5: the anchor the user tapped or selected in, held until a turn
   *  of their carries it; null then. The page draws its outline while set.
   *  Absent from a server older than 2.12. */
  pointed?: string | null;
}

/** One VS Code chat tab as the `ide` slice carries it (design §12).
 *  `id` is the record label: minted once, never reused, the only thing a
 *  client binds to. */
export interface IdeTab {
  id: string;
  label: string;
  folder: string;
  /** the tab's shown name; the id when it has not been titled */
  title: string;
  status: AgentStatus;
  /** a VS Code window is attached to this tab */
  connected: boolean;
  /** absolute paths the tab's current turn has written */
  touching: string[];
  /** a model id, or 'auto' */
  model: string;
  effort?: string;
  platform?: string;
  /** on Auto: the last pick, `{model, tier, auto_rule}`; `{}` before the
   *  first turn and off Auto. Absent from an engine that predates it. */
  auto_pick?: { model?: string; tier?: string; auto_rule?: string };
  opened_at: number;
  /** this tab's own bounded conversation — never the main one */
  lines: ConversationLine[];
  /** spoken messages the voice router sent while the tab was mid-turn; each
   *  goes when the turn ends (design §4.2). Absent from an older engine. */
  pending?: string[];
}

/** One row of a folder's tab list, as `ide_open` / `ide_new_tab` return it. */
export interface IdeTabRow {
  id: string;
  title: string;
  status: AgentStatus;
  model: string;
  connected: boolean;
}

/** One entry of the model picker, generated from the engine's registry. */
export interface ModelOption {
  platform: string;
  tier: string;
  tiers: string[];
  model: string;
  effort: string;
  roles: string[];
  available: boolean;
  /** why it is unavailable; '' when it is not */
  reason: string;
}

export interface IdeSlice {
  tabs: Record<string, IdeTab>;
  /** absent from an engine that predates the picker */
  models?: ModelOption[];
}

export interface AgentsSlice {
  agents: Record<string, AgentRecord>;
  scratchpad: ScratchpadSlot;
}

/** Home's projection of `agents` (phone Home payload, option 1): the same
 *  records, only the ones Home draws — a lane spawned, running or blocked
 *  (Orbital/Rack's ring), or an open VS Code tab (the dock reads its
 *  `updated_at`). Absent from an older backend; Home then reads `agents`
 *  (`useWired`). */
export interface AgentsLiveSlice {
  agents: Record<string, AgentRecord>;
}

/** The bell's projection of `agents` (on-demand remote design §2.1): only
 *  rows where `needs_you` is true, cut to the fields `deriveNews` and
 *  `deriveBlocked` read. Absent from an older backend; the bell then reads
 *  `agents` (`useWired`). */
export interface AgentsNewsSlice {
  agents: Record<string, AgentRecord>;
}

export interface AttentionItem {
  text: string;
  source: string;
  priority: string | number;
  tag?: string;
  ref?: string;
  queued_at?: number;
  expires_at?: number | null;
  [k: string]: unknown;
}

export interface PendingConsent {
  label?: string;
  obj?: Record<string, unknown>;
}

/** One thing the user owes, ranked by the server (vori/attention.py `rows`). Stored
 *  items and adapted live gates share this shape. `id`, `goal_id` and
 *  `source_id` are ids (decision 0035), never display names. */
export interface AttentionRow {
  id: string;
  action: string;
  kind: 'approve' | 'answer' | 'do' | 'review' | 'acknowledge';
  why: string;
  ref: string;
  goal_kind: '' | 'stream' | 'project';
  goal_id: string;
  source_kind: string;
  source_id: string;
  parts: Array<{ source_id: string; action: string; why: string; ref: string; at: number }>;
  n_parts: number;
  done_when: string;
  due_at: number;
  not_before: number;
  facts: Record<string, unknown>;
  state: 'open' | 'done' | 'dropped' | 'expired' | 'superseded';
  raised_at: number;
  seen_at: number;
  closed_at: number;
  closed_by: string;
  closed_note: string;
}

/** An item Ginu closed for the user in the last 24 hours, listed so they can audit
 *  it (attention redesign D6). The user's own closes are not listed. */
export interface ClosedForYou {
  id: string;
  action: string;
  state: 'done' | 'dropped' | 'expired' | 'superseded';
  closed_by: 'conversation' | 'auto' | 'janitor';
  /** what was observed or said: how it was known */
  closed_note: string;
  closed_at: number;
}

export interface AttentionSlice {
  queue: AttentionItem[];
  /** absent from a backend older than the attention redesign: the browser
   *  must tolerate that and show only the safe subset */
  items?: AttentionRow[];
  /** Closed for the user in the last 24 hours, newest first; absent from an older
   *  backend */
  closed_for_you?: ClosedForYou[];
  awaiting_answer: boolean;
  pending_consent: PendingConsent;
  pacing: {
    gap_s: number;
    nudge_gap_s: number;
    unanswered: number;
    muted: boolean;
    silent_until: number;
  };
}

export interface PermissionAsk {
  agent: string;
  action_class: string;
  /** a human sentence ("push to origin main") — string in every fixture */
  obj: string | Record<string, unknown>;
  irreversible: boolean;
  asked_at: number;
  tool_input: unknown;
  tool: string;
  can_always: boolean;
  tool_label?: string;
  server?: string;
  can_always_server?: boolean;
  /** `ide:<tab id>` when a VS Code tab (or a lane it spawned) is who asked;
   *  absent otherwise */
  origin?: string;
  /** with `origin`: false = waiting in VS Code; true = moved to the app
   *  (the tab closed, or no VS Code client for two minutes), so the app
   *  answers it */
  fallback?: boolean;
  /** the sub-agent's own label when one inside the origin tab asked */
  subagent?: string;
  restorable?: boolean;
  /** the id the gate holds this ask under; a card's identity */
  request_id?: string;
  /** why it reached you (permission modes §5.2): "serious" always asks,
   *  "mode" because of the mode you chose, "judge" when Ginu wasn't sure */
  why?: 'serious' | 'mode' | 'judge' | string;
  /** the judge's sentence, when Ginu escalated it */
  reason?: string;
  /** the line the card shows under the object; "" for a mode ask */
  why_line?: string;
  /** closed by hand: hidden, unanswered, kept so it can be brought back */
  dismissed?: boolean;
  dismissed_at?: number;
  [k: string]: unknown;
}

export interface PermissionsSlice {
  pending: PermissionAsk[];
  standing_grants: string[];
  server_grants: string[];
  tool_grants: string[];
  /** where each standing grant was made: `<tier>:<name>` (class, server,
   *  tool) -> `ide:<tab id>` or `app`; a grant with no entry predates it */
  grant_origins?: Record<string, string>;
  mode: string;
  /** the last 100 showable decisions, oldest first (permission modes §6.2).
   *  Optional throughout: an older server sends none of these. */
  recent?: PermissionRow[];
  /** classes that always reach you, in every mode */
  serious?: string[];
  /** per engine, per mode: can it be honoured, and why not */
  modes?: Record<string, Record<string, { available: boolean; reason: string }>>;
  /** the main session's engine ("claude" | "codex" | "gemini") */
  engine?: string;
  mode_labels?: Record<string, string>;
  mode_descriptions?: Record<string, string>;
}

/** One decision from the permission log, as the Activity list shows it. */
export interface PermissionRow {
  ts: number;
  outcome: string;
  class?: string;
  obj?: string;
  tool?: string;
  label?: string;
  mode?: string;
  actor?: 'main' | 'worker' | string;
  verdict?: string;
  reason?: string;
  why?: string;
  why_asked?: string;
  engine?: string;
  irreversible?: boolean;
}

export interface ReviewActive {
  id?: string;
  agent?: string;
  files?: string[];
  selection?: unknown;
  base_version?: string | number;
  opened_at?: number;
  [k: string]: unknown;
}

/** A parked ("not now") review — reviewdefer brief §2/§3. `target` names
 *  how to reopen it: `{type:'task', label}` re-issues `review_open`;
 *  `{type:'work', project, stage}` re-issues `stage_review`. */
export interface ReviewPendingItem {
  key: string;
  kind: 'review-pending';
  label: string;
  display: string;
  target:
    | { type: 'task'; label: string }
    | { type: 'work'; project: string; stage: string }
    | { type: 'work_file'; scope: string; name: string };
  deferred_at: number;
  [k: string]: unknown;
}

export interface ReviewSlice {
  active: ReviewActive;
  lease_paths: string[];
  /** older backends never send this — code reading it must default to []. */
  pending?: ReviewPendingItem[];
}

export interface MemoryFile {
  name: string;
  kind: string;
  lines: number;
  updated_at: number;
  provenance: string;
  [k: string]: unknown;
}

export interface DreamerPassSummary {
  id: string;
  finished: string;
  verdict: 'routine' | 'wants-a-look';
  counts: Record<string, number>;
  attention_items: number;
}

export interface MemoryMetaSlice {
  /** the old flat-file index; stays until the tab reads the vault queries */
  files: MemoryFile[];
  incognito: boolean;
  /** memory spec §9.6 — the vault-backed shape; bounded by construction */
  counts: {
    'about-me'?: number;
    products?: number;
    projects?: Record<string, number>;
    conventions?: number;
    decisions?: number;
  };
  assumptions_unconfirmed: number;
  unreconciled: number;
  embedding: {
    model?: string;
    status?: 'ready' | 'loading' | 'model_downloading' | 'unavailable';
    count?: number;
  };
  last_write: { at?: string; actor?: string; reason?: string; path?: string };
  dreamer: {
    status?: 'idle' | 'running' | 'failed';
    current?: { pass_id: string; started: string; stage: string } | null;
    scheduled?: Array<{ trigger: string; use_when: string; next: string }>;
    recent?: DreamerPassSummary[];
  };
}

export interface SettingsSlice {
  voice: string;
  speed: { current: number; default: number; min: number; max: number; step: number };
  /** Optional because a frontend built before this field shipped has no
   *  volume control to feed it. */
  volume?: { current: number; default: number; min: number; max: number; step: number };
  tone: Tone;
  verbosity: string;
  diagnostics: boolean;
  ui: { components: boolean; panels: boolean };
  keyboard: Array<{ keys: string; action: string; advertised?: boolean }>;
  /** Settings > Shortcuts overrides, by action id and platform (`null` =
   *  explicitly unbound). Optional because an older backend has none. `dropped`
   *  lists stored ids that no longer resolve: reported, never applied. */
  keybindings?: { version: number; overrides: Record<string, Partial<Record<'mac' | 'win' | 'linux', string | null>>>; dropped?: string[] };
  model: string;
  worker_model: string;
  adaptive: {
    eagerness: number;
    /** The learner's offset off the centre, and the resulting live bar
     *  (design §2.12.4, T2b.2). Optional because an older backend never sends
     *  them. */
    eagerness_offset?: number;
    eagerness_bar?: number;
    pause_floor_ms: number;
    pause_floor_prior_ms: number;
  };
  /** how many tasks may run at once (workercap) — vori/config.py's
   *  WORKER_CAP/_DEFAULT/_MAX */
  worker_cap: { current: number; default: number; min: number; max: number };
  provenance: Record<string, 'instructable' | 'adaptive' | (string & {})>;
  /** the web scratchpad's own idle-close (padclose §2) — vori/config.py's
   *  SCRATCHPAD_AUTOCLOSE / SCRATCHPAD_IDLE_* / SCRATCHPAD_CLOSE_COUNTDOWN_S,
   *  seeded here so the balance is tunable without a frontend rebuild.
   *  `autoclose` is optional: an old backend that predates this flag won't
   *  send it at all, and that must read as off, not crash on `undefined`. */
  scratchpad: {
    autoclose?: boolean;
    idle_floor_s: number;
    idle_per_chars: number;
    idle_per_chars_s: number;
    idle_ceiling_s: number;
    countdown_s: number;
  };
  /** The engine table (tasks.md §1.2, design.md §7) — `vori/models.py`'s
   *  `engine_slice_view()`. `source` is `default` (nothing stored),
   *  `user` (a pinned override) or `auto` (a stored, unpinned override —
   *  the auto-mapping fallback of tasks.md §1.4, once it exists). An old
   *  backend predating this key sends no `engine` field at all — render
   *  `NotWired`, never an empty table (§1.3). */
  engine: {
    platform: string;
    platforms: string[];
    platform_reasons?: Record<string, string | null>;
    stored_platform?: string;
    fallback?: string | null;
    platform_models?: Record<string, { single_model: string | null; apex: string | null }>;
    /** Runtime facts about each CLI, never account facts: `auth` is one of
     *  `authenticated` / `unauthenticated` / `unknown` / `unavailable` and
     *  `login` is that CLI's own sign-in command, carried so a button here
     *  cannot drift from what the backend would actually run. No email, no
     *  organisation, no token — `vori/cli_discovery.py` promises that and
     *  this type is the shape of the promise. */
    availability?: { id: string; label: string; installed: boolean | null; auth: string; version: string; login?: string }[];
    discovery?: { running: boolean; checked_at: number | null };
    /** What the reasoning-effort control may offer, per platform. Empty
     *  for a CLI with no such axis (the Claude CLI has none), which is how
     *  the row knows not to draw the control at all. */
    effort_choices?: Record<string, string[]>;
    /** `effort` is the stored override or null; `default_effort` is what the
     *  adapter declares, so the row can show the live value either way.
     *  Both absent from a backend predating the effort axis. */
    /** One row per tier, plus `conversation` — the model the voice
     *  conversation itself runs on, which no tier row reaches. `model` is
     *  what the row actually runs right now: the alias, unless the CLI's
     *  own list no longer offers it (`missing`), in which case the
     *  recommendation while the pin stays stored. Both absent from an
     *  older backend, as is the `conversation` row. */
    rows: Record<string, { alias: string | null; pinned: boolean; source: 'default' | 'auto' | 'user'; default_model?: string | null; effort?: string | null; default_effort?: string; model?: string | null; missing?: boolean }>;
    cli_version: string;
    mapped_at: number | null;
    /** The auto-mapper's last attempt (tasks.md §1.4), in memory on the
     *  backend rather than stored — `never` until one runs this session.
     *  `note` is the line the page shows: what a pass changed and what it
     *  folded, or why it could not be made. A backend predating the
     *  auto-mapper sends no `mapping` at all, so read it guarded. */
    mapping?: {
      state: 'never' | 'running' | 'ok' | 'failed';
      note: string | null;
      at: number | null;
    };
    /** The Workers tab's own section (dualstack): whether spawned tasks
     *  override the platform above, and if so, per tier. `override: false`
     *  — the default — means every tier inherits `platform` live; it is
     *  not a snapshot copied at some past moment. `tiers` holds the raw
     *  stored choice per tier ('' = inherited); `resolved` is what a
     *  worker at that tier lands on RIGHT NOW, fallback note included, so
     *  the screen never has to reimplement the inheritance-plus-fallback
     *  chain to show it honestly. Absent entirely from a backend
     *  predating this key. */
    worker?: {
      override: boolean;
      tiers: Record<string, string>;
      resolved: Record<string, { platform: string; fallback: string | null }>;
      inherits_from: string;
    };
    /** Every model each registered engine offers, tiered
     *  (`vori/engine_models.py`), keyed by platform id. Absent from an
     *  older backend. */
    catalogs?: Record<string, EngineModelCatalog>;
    /** Per-agent model overrides (`vori/agent_models.py`), keyed by agent
     *  slug — only agents that still exist. Absent from an older backend. */
    agent_overrides?: Record<string, AgentModelOverride>;
    /** A Settings engine change the live conversation has not moved onto
     *  yet (`models.note_engine_switch`): from the click until the context
     *  swap lands or gives up, else null. Absent from an older backend. */
    switching?: {
      from: string; to: string;
      /** Where the swap is: `preparing` (armed), `handover` (note being
       *  written), `starting` (new engine coming up), `waiting` (ready,
       *  waiting for a pause). Absent from an older backend. */
      stage?: 'preparing' | 'handover' | 'starting' | 'waiting';
    } | null;
    /** The last switch that gave up: the conversation stayed on `live`.
     *  Cleared when the next switch starts. Absent from an older backend. */
    switch_failed?: { to: string; live: string; reason: string } | null;
  };
  /** ON-5 — the basic-usage reporting choice, from the machine-local
   *  first-run record rather than the vault: it is a fact about this
   *  installation, and a vault synced to a second machine must not carry
   *  the first machine's answer. `enabled` is false until the gate has
   *  been answered, because no report may precede the disclosure.
   *  Optional: a backend older than onboarding sends nothing here. */
  reporting?: {
    enabled: boolean;
    disclosure_version: string;
    decided_at: string;
  };
  /** Owner detection —
   *  `vori/session.py` `_owner_view()`. Optional: a backend older than
   *  ownerbuild sends nothing, and the section must say it is unavailable
   *  rather than render a toggle with nothing behind it. */
  owner?: OwnerState;
  /** The theme choice, one per install (vori/appearance.py): a palette id,
   *  `system`, or `system:<family>` (follow the device's own light/dark in
   *  that family). `null` = nothing stored yet. Optional: an older backend
   *  sends nothing and the page keeps its device-local choice. */
  appearance?: { theme: string | null };
}

/** One agent's model override. `platform` and `model` are ids, never
 *  labels (decision 0035). `always: false` — applies only when the agent
 *  would run on `platform` anyway; `true` — the agent always runs there.
 *  `missing`: the model left that CLI's own list; `unavailable`: why the
 *  engine can't run right now, or "". Either way the agent runs on its
 *  tier instead. */
export interface AgentModelOverride {
  platform: string;
  model: string;
  always: boolean;
  missing: boolean;
  unavailable: string;
}

/** One model an engine offers. `id` is what is stored and sent — never
 *  `label`, the CLI's display name (decision 0035). `tier` is one of
 *  light / standard / deep / apex, or `other` when the adapter's name
 *  families can't place it. */
export interface EngineModel {
  id: string;
  label: string;
  tier: string;
  description: string;
  default: boolean;
}

/** `source: 'cli'` — the CLI listed its own models, so the list is
 *  authoritative and a pinned model absent from it is missing.
 *  `'registry'` — the CLI has no listing (Claude) or none has run yet;
 *  vori's own declaration stands in. `error` is why the last listing
 *  failed; `models` is then the previous good list, never empty. */
export interface EngineModelCatalog {
  platform: string;
  source: 'cli' | 'registry';
  authoritative: boolean;
  at: number | null;
  error: string | null;
  refreshing?: boolean;
  models: EngineModel[];
}

/** One slot of a guided voiceprint recording. `ok` is null until the slot
 *  has been judged, true for a good sample (green tick), false for a bad
 *  one, with `reason` saying why in plain words. */
export interface OwnerEnrolItem {
  n: number;
  ok: boolean | null;
  reason: string | null;
}

export interface OwnerEnrolment {
  /** prompting: vori is speaking the instruction (not listening yet);
   *  listening: read the phrase now; checking: a clip is being judged;
   *  finished: the voiceprint was saved and read back;
   *  cancelled / error: nothing was saved — `message` says why. */
  state: 'prompting' | 'listening' | 'checking' | 'finished' | 'cancelled' | 'error';
  /** 1-based slot being asked; equals `total` once every slot is good. */
  step: number;
  total: number;
  /** How many slots hold a good sample. */
  done: number;
  /** The phrase to read for the current slot. */
  prompt: string;
  items: OwnerEnrolItem[];
  /** Extra advice after three failures in a row on one slot. */
  tip: string | null;
  message: string | null;
  /** The microphone this recording is for (always the one in use when it
   *  started). Absent from a backend older than per-mic voiceprints. */
  mic_label?: string;
}

/** One voiceprint row (per-mic plan §6). `key_id` is a hash of the device
 *  id, or `unknown` for the first voiceprint, recorded before vori knew
 *  which mic it was on. Never a raw device id, never an embedding. */
export interface OwnerPrintRow {
  key_id: string;
  label: string;
  /** This is the mic in use right now. */
  in_use: boolean;
  /** The mic is plugged in / in the device list. */
  connected: boolean;
  status: 'legacy' | 'recorded';
  /** epoch seconds */
  recorded_at: number | null;
  samples: number;
  /** This is the phone's voiceprint, not a microphone's. */
  phone?: boolean;
}

/** One recent match score, newest last: what the strictness slider is set
 *  from. `line` is the acceptance line it was judged at. */
export interface OwnerScore {
  ts: number | null;
  score: number;
  line: number | null;
  accepted: boolean;
  audio: 'local' | 'remote';
}

export interface OwnerState {
  /** A voiceprint model exists on this machine. */
  available: boolean;
  /** The effective switch: env override, else the preference, else
   *  "a guided voiceprint is recorded". */
  active: boolean;
  /** Active, recorded, model present, guest mode off: voices are filtered. */
  protecting: boolean;
  preference: 'default' | 'on' | 'off';
  env_override: 'on' | 'off' | null;
  /** `/owner off` guest mode for this session: anyone may talk. */
  guest_open: boolean;
  /** Guided recording is possible right now; when not, `record_blocker`
   *  is the reason to show (phone is the input, incognito, no model…). */
  can_record: boolean;
  record_blocker: string | null;
  print: {
    status: 'none' | 'legacy' | 'recorded' | 'unreadable';
    /** epoch seconds */
    recorded_at: number | null;
    samples: number;
  };
  enrolment: OwnerEnrolment | null;
  /** On-screen only, never spoken. near_miss: a voice scored just under
   *  the line several times; rejections: many voices refused recently;
   *  no_print_for_mic: the mic in use has no voiceprint of its own while
   *  others exist ("Record one now?"). */
  notice: {
    kind: 'near_miss' | 'rejections' | 'no_print_for_mic' | 'no_phone_print';
    since: number;
    count?: number;
    key_id?: string;
    mic_label?: string;
    /** For no_print_for_mic raised by near misses on the fallback line. */
    trigger?: 'near_miss' | 'rejections';
  } | null;
  /** One row per voiceprint. Absent from an older backend. */
  prints?: OwnerPrintRow[];
  /** The mic in use. `key_id` null: this computer can't tell mics apart.
   *  Null while the phone holds the audio. Absent from an older backend. */
  mic?: { key_id: string | null; label: string; has_print: boolean } | null;
  /** The phone route: whether it holds the audio now and has a voiceprint
   *  of its own. Phone audio is judged by that print alone; with none it is
   *  accepted unchecked and the `no_phone_print` notice shows. */
  phone?: { in_use: boolean; has_print: boolean };
  /** The strictness slider. `value` judges now; `default` is the automatic
   *  line; `custom` is true when `value` was set by hand. */
  line?: { value: number; default: number; custom: boolean; min: number; max: number };
  /** The last few accepted/refused match scores, oldest first. */
  scores?: OwnerScore[];
}

export interface ProfileField {
  key: string;
  value: string;
  learned: string;
}

export interface UsageSession {
  session: string;
  started_ms: number;
  ended_ms: number;
  turns: number;
}

export interface ProfileSlice {
  fields: ProfileField[];
  /** Local session history. Optional because older servers omit it. */
  usage?: UsageSession[];
  /** Whether Ginu may ask profile questions by voice. Optional: older
   *  servers omit it. */
  ask?: { mode: 'on' | 'later' | 'never'; deferred_until: number };
}

/** One inference role's line in the platform-independence report (design
 *  §2.10, T1.9): a present backend's identity and measurement, or an
 *  absence and its reason — never both. `budget_s`/`measured_s`/`met` are
 *  absent for a role with no budget (`embedding`), same as the report's
 *  own JSON. */
export interface MachineRoleRow {
  backend?: string;
  device?: string;
  /** the model size loaded, where the backend has a choice (stt) */
  tier?: string;
  /** the runtime and its version, e.g. "onnxruntime 1.29.0" */
  runtime?: string;
  /** intra-op threads the runtime was given */
  threads?: number;
  measured_s?: number;
  budget_s?: number;
  met?: boolean;
  /** present only on an absent role — the reason, never a boolean */
  absent?: string;
  /** the graphics adapter an accelerated backend runs on (Windows GPU
   *  speech, W15); absent otherwise and from an older backend */
  adapter?: string;
  /** "<candidate>: <reason>" for a GPU candidate this role passed over or
   *  was moved off (W15); absent when there is none */
  tried_gpu?: string;
}

/** The eighth service's row in the platform-independence report (design
 *  §2.11, T2.10) — the one service with a live measurement, so its row is
 *  a record rather than a bare id string like the other seven. Every
 *  field is read off the selected `AudioDevice`, never invented: `duplex`/
 *  `half_duplex_while_rendering` are its declared capabilities,
 *  `cancellation` is `str(Cancellation(...))`'s four-state sentence
 *  (T2.9 — never a boolean), `verdict` is the same measurement's erle
 *  figure or reason, and `round_trip_ms` is `latency()`'s capture and
 *  playback-queue milliseconds added together. */
export interface MachineAudioServiceRow {
  implementation: string;
  candidates_tried: string[];
  duplex: boolean;
  half_duplex_while_rendering: boolean;
  input: string;
  output: string;
  cancellation: string;
  verdict: string;
  round_trip_ms: number;
  bypass_supported: boolean;
}

/** One OS service's row (design §2.10, T2.10): the selected
 *  implementation's id as a bare string, `{absent: reason}` when this
 *  target or this machine has none, or — audio only —
 *  `MachineAudioServiceRow`. */
export type MachineServiceValue = string | { absent: string } | MachineAudioServiceRow;

export interface MachineSlice {
  input_device: string;
  output_device: string;
  device_pair: string;
  coupled: boolean;
  /** `watchdog` (frame-path health) and `aec` (a browser transport's own
   *  diagnosis) are the two keys every backend has always sent; the
   *  platform-independence audio service (T2.9) adds one more, the local
   *  implementation's id (e.g. `coreaudio_vpio`) or `audio` when nothing
   *  verified — so this is open-ended rather than the two fixed keys it
   *  used to be. */
  audio_health: Record<string, string>;
  wakelock_reasons: string[];
  /** The microphone permission as a named state with a way out of it
   *  (onboarding design §7.2). Additive — read it guarded. `undetermined`
   *  and `no_prompt` need an OS query and arrive with
   *  platform-independence's `MicPermission.state()`; nothing writes them
   *  today. */
  mic_permission: {
    state: 'unknown' | 'granted' | 'denied' | 'undetermined' | 'no_prompt';
    hint: string;
  };
  /** platform-independence T1.9, design §2.10 — one row per inference role
   *  (stt, tts, vad, turn, addressing, fingerprint, embedding), keyed by
   *  role name. Optional, not just empty: an older backend never sends
   *  this key at all, and the Machine section must render with it
   *  entirely absent rather than assume the key exists. */
  roles?: Record<string, MachineRoleRow>;
  /** Every OS service (design §2.10/§2.11, T2.10), keyed by
   *  `platform.services.SERVICES`'s eight names — audio included.
   *  Optional and additive, same reasoning as `roles`: an older backend
   *  never sends this key, and the Machine section reads it guarded. */
  services?: Record<string, MachineServiceValue>;
  /** platform-independence T3.7, design §2.9's last paragraph — the model
   *  tier switch. `vori/inference/tier.py`'s `TierState.as_dict()`, or
   *  absent/`{}` before any machine has ever measured (a fresh install, or
   *  an older backend). `reason` is `"mac-exempt"` | `"no-measurement"` |
   *  `"measured"`; `trigger` is why THIS decision was taken —
   *  `"first_boot"` | `"accelerator_appeared"` | `"backend_changed"` |
   *  `"user_requested"`. `tier` is ct2's `turbo`/`small`, or a ladder
   *  backend's `small`/`base`/`tiny` (Windows ARM64's `whisper_onnx`);
   *  `backend`/`measured_tier` name what ran the pass — absent on a record
   *  written before they existed. */
  model_tier?: {
    tier: 'turbo' | 'small' | 'base' | 'tiny';
    reason: string;
    target: string;
    accelerated: boolean;
    measured_s: number | null;
    measured_at: number;
    trigger: string;
    backend?: string;
    measured_tier?: string;
  };
  /** Settings > Voice > Audio devices (`vori/audio_devices.py`). One row per
   *  output -> input device PAIR vori has a stored echo check for, plus the
   *  pair in use. Absent/`{}` on an older backend, and until the session has
   *  published once — read it guarded. `enabled: false` means echo probing is
   *  switched off, so there is nothing to list. */
  audio_devices?: {
    enabled?: boolean;
    rows?: MachineAudioDeviceRow[];
  };
  /** Settings > Voice > Devices picker (`vori/audio_choice.py:slice_body`).
   *  Absent/`{}` on an older backend and until the session has published
   *  once — read it guarded. */
  audio_choice?: MachineAudioChoice;
  /** The echo re-check offer (`session._echo_publish`). `asking` = waiting for
   *  Re-check / Not now (or a spoken yes/no); `checking` = the test sound is
   *  being played. Null/absent when nothing is open — read it guarded. */
  echo_recheck?: { state: 'asking' | 'checking'; pair: string } | null;
}

/** One device in `machine.audio_choice`. A chosen device that is not
 *  connected is still a row, `available: false`, under its stored name. */
export interface AudioDeviceRow {
  /** the OS's own id (CoreAudio UID on the Mac) — the only thing matched */
  id: string;
  name: string;
  /** built-in, bluetooth, usb, hdmi, displayport, airplay, thunderbolt,
   *  virtual, aggregate, or empty */
  transport: string;
  is_default: boolean;
  available: boolean;
}

export type AudioKind = 'input' | 'output';

export interface MachineAudioChoice {
  /** false -> the lists are empty and `why` says why */
  supported: boolean;
  why: string;
  inputs: AudioDeviceRow[];
  outputs: AudioDeviceRow[];
  /** the stored choice: a device id, or null = follow the system */
  selected: { input: string | null; output: string | null };
  /** the id vori is actually on, per leg (null = no device) */
  in_use: { input: string | null; output: string | null };
  /** per leg, present only when the chosen device was replaced by the
   *  default: the sentence saying why */
  fallback: { input?: string; output?: string };
  switching: boolean;
  /** a sentence when there is no local audio to switch (text mode), else null */
  blocked: string | null;
  /** who holds the audio now; flips on adopt and come-home */
  audio_home: 'local' | 'remote';
}

/** `state`: `checked` = a stored measurement (`coupled` is what it found);
 *  `unchecked` = nothing trustworthy stored; `earphones` / `speakers` = the OS
 *  names the output, so no measurement is needed (pair in use only). */
export interface MachineAudioDeviceRow {
  /** `"<output id> → <input id>"` — what the acts take */
  key: string;
  output: { id: string; name: string };
  input: { id: string; name: string };
  state: 'checked' | 'unchecked' | 'earphones' | 'speakers';
  coupled: boolean | null;
  detail: string;
  current: boolean;
  checking: boolean;
  /** why the last check failed; empty when it did not */
  error: string;
  can_check: boolean;
  /** shown in place of the button when `can_check` is false */
  why_not: string;
  can_forget: boolean;
}

/** The ops-log channel (`machine-channel.md` §4.2/§5, D3) — vori's account
 *  of its own work, kept apart from `ConversationSlice` so a work burst
 *  never buries the exchange. Named `MachineChannelSlice`, mirroring
 *  `schema.py`'s own naming note: `MachineSlice` above is already taken by
 *  the device/audio slice. */
export interface MachineChannelLine {
  kind: LineKind;
  text: string;
  /** a `held` row only (machine-channel.md §6.3/§6.7) */
  status?: 'recovered' | 'left' | 'stopped';
}

export interface MachineChannelSlice {
  lines: MachineChannelLine[];
  /** wall time of the newest entry the model has fetched (`taskctl machine
   *  ack`), 0 until the first fetch */
  cursor: number;
  /** wall time of the open pause marker, 0 when not paused */
  pause_at: number;
}

/** The Work section, computed from the
 *  vault on every write — nothing here is stored (D3, D16). */
export type ArtifactKind =
  | 'repo' | 'package' | 'doc' | 'pipeline' | 'dashboard' | 'test-suite' | 'custom';
export type StageName = 'research' | 'requirements' | 'design' | 'tasks';

export interface WorkArtifact {
  kind: ArtifactKind;
  /** the remote URL or the name — never a path (D8) */
  identity: string;
  /** presentation only, '' falls back to identity in the UI */
  name: string;
  /** presentation only, '' when none was given and none could be derived */
  url: string;
  /** presentation only */
  description: string;
  /** kind === 'custom' only: the name the screen shows a card for — the
   *  card IS this string, so it's what makes the kind exist at all */
  custom_type: string;
  /** what the dreamer can do with this kind */
  promise: string;
  /** this machine's map, '' when unmapped (amber: "no local path · ask me") */
  path: string;
  /** is this thing real, and could we reach it (vori/verify.py) */
  verification: WorkVerification;
}

/**
 * THREE outcomes, worded differently on purpose, plus two quiet ones:
 * - `verified`        it exists and we reached it — the green tick.
 * - `unreachable`     we could not reach it: auth wall, network, timeout.
 *                     NOT a failure of the artifact. A private repo is
 *                     real; if this read like a typo the user would learn to
 *                     ignore the mark and the mark would be worth nothing.
 * - `missing`         we reached the place it should be and it is gone.
 *                     The only one that ever raises a flag.
 * - `not-verifiable`  no honest check exists for this kind (dashboards,
 *                     test suites, custom) or for this identity (a bare
 *                     package name doesn't say which registry). Neutral —
 *                     never a complaint.
 * - `pending`         nothing checked yet. `checking` tells the two
 *                     pending cases apart: a check in flight right now,
 *                     versus one that has simply never run.
 */
export interface WorkVerification {
  state: 'pending' | 'verified' | 'unreachable' | 'missing' | 'not-verifiable' | (string & {});
  /** one short human clause: what we actually observed */
  reason: string;
  /** wall seconds, 0 when never checked */
  checked_at: number;
  /** a check is in flight right now (runtime only, never stored) */
  checking: boolean;
  /** repo only: an existing checkout on this machine. Reported apart from
   *  the remote's own answer — having a copy is not the remote existing.
   *  Verification NEVER clones; a checkout is something the user asks for. */
  local: string;
  /** was verified before, is missing now, and has been missing on two
   *  consecutive dreamer runs — the only thing that reaches attention */
  flagged: boolean;
}

export interface WorkLearned {
  decisions: number;
  conventions: number;
  total: number;
}

/** One row of `work.learned {scope, limit?}` — a decision or convention
 *  recorded at a product or project scope, newest confirmed first. The
 *  reply is `WorkLearnedNote[]`. Read the whole body on expand with
 *  `memory.note { id }`. */
export interface WorkLearnedNote {
  id: string;
  kind: 'decision' | 'convention';
  title: string;
  /** first non-heading line of the body, markdown stripped, ≤140 chars */
  summary: string;
  /** the note's `last_confirmed` stamp, as the vault stores it */
  confirmed_at: string;
}

/** One agent/skill/surface/workflow that names this product in its own
 *  `products` field — a pure read of the item, never a second store
 *  (Extensions design decision 18). */
export interface WorkProductExtensionRef {
  kind: 'agent' | 'skill' | 'surface' | 'workflow';
  slug: string;
  name: string;
}

export interface WorkProduct {
  slug: string;
  name: string;
  description: string;
  status: 'active' | 'archived' | (string & {});
  artifacts: WorkArtifact[];
  build_test: string;
  guidelines: string;
  projects_open: number;
  projects: string[];
  learned: WorkLearned;
  /** optional: an older backend does not send this yet */
  extensions?: WorkProductExtensionRef[];
  updated_at: number;
}

export interface WorkStage {
  exists: boolean;
  state: 'not-started' | 'drafted' | 'accepted' | (string & {});
  fact: string;
  updated_at: number;
}

/** One `tasks.md` checkbox line (work-redesign task 2). `heading` is the
 *  nearest preceding `##` heading, '' when the file has none. `line_from`/
 *  `line_to` are 1-indexed and inclusive, the checkbox line plus whatever
 *  body follows it up to the next row, heading, or eof — sliced client-side
 *  to render the row's body. `board` is the matched board card's status
 *  verbatim, '' when no card matches. */
export interface WorkTaskRow {
  n: number;
  /** Stable checkbox binding, already emitted by Work.project. Older
   * servers may omit it; a missing id must never guess a runnable task. */
  task_line_id?: string;
  title: string;
  done: boolean;
  heading: string;
  line_from: number;
  line_to: number;
  board: string;
}

export interface WorkProject {
  slug: string;
  name: string;
  product: string;
  status: 'active' | 'complete' | 'cancelled' | 'archived' | (string & {});
  /** Restoration breadcrumb only; not another current status. */
  archived_from?: 'active' | 'complete' | 'cancelled' | (string & {});
  problem: string;
  /** one line of the brief for the project card: first non-heading line,
   *  markdown stripped, ≤140 chars; '' for an empty brief */
  summary?: string;
  stage: StageName;
  stage_label: string;
  stages: Record<StageName, WorkStage>;
  tasks: { open: number; done: number; board_open: number; rows: WorkTaskRow[] };
  learned: WorkLearned;
  updated_at: number;
}

export interface WorkStream {
  slug: string;
  name: string;
  kind: 'project' | 'loose' | (string & {});
  /** the project slug this stream is bound to; '' for kind:loose */
  project: string;
  state: 'owned' | 'parked' | 'done' | (string & {});
  /** what would make this finished, in the user's words or the model's. '' when it
   *  has not been worked out yet — never a gate on owning something */
  done_when: string;
  /** epoch seconds of the last EXPLICIT touch (own / touch). An entry that
   *  predates the field falls back to owned_at, never 0 */
  touched_at: number;
  /** epoch seconds when it was closed, 0 while it is owned or parked. A
   *  closed stream keeps its file and its slug (decision 0035) so a
   *  judgement call that was wrong is visible and reversible */
  done_at: number;
  /** blank (null) for kind:loose — a loose stream has no tasks.md to count */
  done: number | null;
  remaining: number | null;
  /** kind:project whose `project` slug doesn't resolve — the row stays, the count doesn't get guessed */
  unresolved: boolean;
}

export interface ProjectsSlice {
  products: WorkProduct[];
  projects: WorkProject[];
  /** D10: this machine's active project slug, '' for none */
  active: string;
  /** optional: an older backend does not send this yet */
  streams?: WorkStream[];
}

/** `ProjectsSlice.streams` on its own, for Home's register. Absent from an
 *  older backend; Home then reads `projects.streams`. */
export interface StreamsSlice {
  streams: WorkStream[];
}

/** Shell (side-navigation design.md §4): a projection of
 *  `~/.vori/shells.json` plus what tmux says is true right now. `cmd`,
 *  `activity_at` and the live half of `status` come from `list-sessions`;
 *  the rest is the registry file. */
export type ShellStatus = 'running' | 'dead' | (string & {});
/** `running` is alive; `stopped` is a shell that exited (output and exit code
 *  kept, restartable in place); `lost` is a session the host no longer has. */
export type ShellState = 'running' | 'stopped' | 'lost' | (string & {});
export type ShellGroupKind = 'custom' | 'project' | (string & {});

export interface ShellRow {
  id: string;
  name: string;
  /** a ShellGroup.id, or '' for ungrouped */
  group: string;
  cwd: string;
  /** `pane_current_command`, live from tmux */
  cmd: string;
  /** coarse and kept for older readers: `dead` means stopped or lost */
  status: ShellStatus;
  /** optional: an older backend does not send these five — derive `state`
   *  from `status`, and treat the rest as absent */
  state?: ShellState;
  /** running and a command other than the bare login shell is in the foreground */
  busy?: boolean;
  /** a stopped shell's exit status; null otherwise */
  exit_code?: number | null;
  /** the shell rang the bell since it was last looked at */
  attention?: boolean;
  /** `pane_current_path`, live from tmux (falls back to the recorded cwd) */
  path?: string;
  /** connection ids with a pty attached right now — usually 0 or 1 */
  attached_by: string[];
  /** `session_activity`, live from tmux */
  activity_at: number;
  last_input_at: number;
  cols: number;
  rows: number;
  sort_key: number;
}

export interface ShellGroup {
  id: string;
  name: string;
  kind: ShellGroupKind;
  /** a directory, for kind === 'project'; '' for 'custom' */
  path: string;
  sort_key: number;
}

/** The preflight result (§6) — `tmux -V`, run once at manager construction. */
export interface TmuxPreflight {
  present: boolean;
  version: string;
  /** empty when ok; otherwise the sentence the blocking panel shows */
  hint: string;
}

export interface ShellsSlice {
  shells: ShellRow[];
  groups: ShellGroup[];
  tmux: TmuxPreflight;
}

/** Extensions (design-FINAL §2.9). Two slices split by **volatility, not by
 *  area**: the relay pushes a whole slice body on any change to it, so a
 *  trigger's countdown living beside the definitions would re-broadcast
 *  every agent, skill, workflow and surface row on every fire.
 *
 *  Every control on these screens guards on `slices: ['extensions']` FIRST
 *  and only then on its act: guarding on acts alone renders a destructive
 *  control *enabled* against an old server. `undefined`/`null` is
 *  `NotWired`; `[]` is the empty state — different facts, never collapsed. */
export type AutoUpdate = 'inherit' | 'on' | 'off' | (string & {});
export type ExtensionKind =
  | 'agent' | 'skill' | 'trigger' | 'integration' | 'workflow' | 'surface'
  | 'vocab' | (string & {});

/** Where an item came from; null on the slice when it was made here. */
export interface ExtensionSource {
  url?: string;
  kind?: string;
  revision?: string;
  origin_hash?: string;
  installed_at?: string;
  pack?: string;
  [k: string]: unknown;
}

/** The twelve keys every row carries, whatever area produced it. Areas add
 *  their own display fields on top — read those defensively, the frontend
 *  and the Python ship independently. Rows are envelope plus display
 *  fields and never a body: a body is a query. */
export interface ExtensionRow {
  kind: ExtensionKind;
  slug: string;
  name: string;
  use_when: string;
  enabled: boolean;
  products: string[];
  system: boolean;
  /** null when nothing installed it — present-and-null, never absent */
  source: ExtensionSource | null;
  /** THREE-valued. `null` means there is nothing to compare against, which
   *  is not the same fact as "unmodified" and must never render the same. */
  modified: boolean | null;
  update_available: boolean;
  auto_update: AutoUpdate;
  updated_at: number;
  [k: string]: unknown;
}

/** One vocabulary entry, as `vocab.py`'s `_facade_row`/`_row` build it —
 *  the twelve `ExtensionRow` keys plus the fields the design names beyond
 *  them (VO area, implementation task 47 `vocabdef`). `warnings` is
 *  computed on every read (VO-8's common-English-word check), never
 *  stored. */
export interface VocabularyEntryRow extends ExtensionRow {
  written: string;
  spoken: string;
  hear: string[];
  bias: number;
  priority: number;
  note: string;
  warnings: string[];
}

export interface ExtensionsSlice {
  agents: ExtensionRow[];
  skills: ExtensionRow[];
  /** definition fields only — the countdown is on ext_activity */
  triggers: ExtensionRow[];
  integrations: ExtensionRow[];
  /** definition fields only — a live run is on ext_activity */
  workflows: ExtensionRow[];
  surfaces: ExtensionRow[];
  /**
   * The area landed (tasks 47/48), so these are real now — and they are
   * lists, not counts, because the budget strip has to name the words it
   * left out, not just say how many there were. `in_prompt` is in priority
   * order, most important first; the transcriber prompt itself renders it
   * reversed (Whisper keeps the tail of an over-long prompt — measured,
   * see `vori/extensions/vocab_inbound.py`). Every field stays optional:
   * a newer screen must tolerate an older backend.
   */
  vocabulary: {
    entries?: VocabularyEntryRow[];
    in_prompt?: Array<{
      slug: string;
      written: string;
      priority: number;
      bias: number;
    }>;
    budget_chars?: number;
    used_chars?: number;
    /** the same shape as `in_prompt` plus `reason` — never a silent drop */
    dropped?: Array<{
      slug: string;
      written: string;
      priority: number;
      bias: number;
      reason: string;
    }>;
    [k: string]: unknown;
  };
  /** installed pack receipts */
  packs: Array<Record<string, unknown>>;
  /** per-kind counts plus `index_chars`, `rows_chars` and `capped`, for
   *  the landing page (§5.5) — `capped` is the one boolean in the map. */
  counts: Record<string, number | boolean>;
  /** {} until sources-and-updates lands */
  policy: Record<string, unknown>;
}

/** Everything that changes without a human doing anything. */
export interface ExtActivitySlice {
  triggers: Array<{
    slug: string;
    status: string;
    next_due_at: number;
    last_fired_at: number;
    last_outcome: string;
    last_error: string;
    consecutive_errors: number;
    current_interval_s: number;
    /** one-shot (`at`) only: how it ended — fired outcome, `missed` or
     *  `interrupted`; empty until it has, and for every other source */
    spent_outcome?: string;
    spent_at?: number;
    spent_detail?: string;
    [k: string]: unknown;
  }>;
  /** live and suspended workflow runs only — never history */
  runs: Array<Record<string, unknown>>;
  /** the at-most-one checkpoint in front of the user, or {} */
  awaiting: Record<string, unknown>;
  /** the at-most-one install plan awaiting answers, or {} */
  pending_install: Record<string, unknown>;
  /** integration slugs being probed right now */
  probing: string[];
  /** a runtime fact — the dispatcher started — not "hooks are configured" */
  hooks_wired: boolean;
}

/** Whether a newer vori exists, and how far along taking it we are
 *  (updates-and-distribution design §4.1). Derived from one static JSON
 *  object fetched once a day, plus the dismissal in `~/.vori/local.json`
 *  and the auto-update setting in the vault. Never spoken — the top-bar
 *  chip and `/settings/updates` are the whole indication. */
export type UpdateStage = 'idle' | 'fetching' | 'ready' | 'failed';

export interface UpdatesSlice {
  /** this build's own version, i.e. `vori.__version__` */
  current: string;
  /** the manifest's `latest`; '' when a check has never succeeded */
  latest: string;
  /** SemVer(latest) > SemVer(current), decided in Python */
  available: boolean;
  /** release notes for `latest`, markdown, rendered as-is */
  notes: string;
  /** RFC 3339 */
  pub_date: string;
  /** update artefact size in bytes, so consent can say how much it costs */
  size: number;
  min_os: string;
  /** ISO-8601 of the last *successful* check, null if there has never been one */
  checked_at: string | null;
  /** set only by a user-initiated check — a failed background check stays
   *  silent (FR-5, design §2.5) */
  check_error: string | null;
  /** the version the user waved away; the chip hides while it equals `latest` */
  dismissed: string;
  auto_update: boolean;
  stage: UpdateStage;
  stage_error: string | null;
}

export type NoticeSeverity = 'info' | 'warning' | 'outage';

/** One service notice, already validated in Python: plain text only (render
 *  it as text, never markdown or HTML), `title` ≤ 80 and `body` ≤ 280 chars,
 *  `url` https only. An unknown severity from a newer server arrives as
 *  `info`. */
export interface ServiceNotice {
  id: string;
  severity: NoticeSeverity;
  title: string;
  body: string;
  /** ISO-8601 with an offset */
  starts: string;
  /** ISO-8601 with an offset — required; the client drops the notice the
   *  moment this passes, since the next fetch can be half an hour away */
  ends: string;
  url?: string;
}

/** What the operator has asked every install to be told (service-notice
 *  plan): one small JSON file fetched at launch and every half hour, plus
 *  the ids this install has acknowledged. Never spoken and never in the
 *  transcript — the Attention panel and, for `outage`, a thin banner. */
export interface NoticesSlice {
  items: ServiceNotice[];
  /** closed ids, oldest first, capped at 100; a closed id never shows again */
  dismissed: string[];
  /** ISO-8601 of the last successful fetch, null if there has never been one */
  checked_at: string | null;
}

/** Whether this Mac is signed in, whether vori's backend answered, and the
 *  doors it signed in through (identity design §5 item 1).
 *
 *  The pushed copy of `account.status`'s answer, so an open row learns that
 *  the reading moved — a sign-in that finishes in the browser is the case
 *  `staleTime` cannot cover, and §2.2's poll resolving is the push.
 *  `reachable` starts true because unknown is not unreachable. */
export interface AccountSlice {
  signed_in: boolean;
  reachable: boolean;
  /** one row per door, `email` null when the door has none */
  doors: { door: string; email: string | null }[];
  /** Both null until a sign-in gives them; once given, kept even if a later
   *  sign-in's provider is silent about it — Apple only returns the name on
   *  the very first authorisation. */
  name: string | null;
  picture: string | null;
}

export interface AvatarSlice {
  /** The avatar picker's CHOICE, not the photo. The bytes come from the
   *  `avatar.status` query; this slice only says the choice moved, so an
   *  open Profile screen or the nav rail's dot knows to re-read. */
  choice: string | null;
  preset_id: string | null;
}

export interface Slices {
  session: SessionSlice;
  conversation: ConversationSlice;
  agents: AgentsSlice;
  agents_live: AgentsLiveSlice;
  agents_news: AgentsNewsSlice;
  ide: IdeSlice;
  attention: AttentionSlice;
  permissions: PermissionsSlice;
  review: ReviewSlice;
  memory_meta: MemoryMetaSlice;
  settings: SettingsSlice;
  profile: ProfileSlice;
  machine: MachineSlice;
  machine_channel: MachineChannelSlice;
  projects: ProjectsSlice;
  streams: StreamsSlice;
  shells: ShellsSlice;
  extensions: ExtensionsSlice;
  ext_activity: ExtActivitySlice;
  updates: UpdatesSlice;
  notices: NoticesSlice;
  account: AccountSlice;
  avatar: AvatarSlice;
}

export type Root = Record<SliceName, number>;

// -- scratchpad component payloads (vori/components.py VOCABULARY) -----------

export type ComponentKind =
  | 'code' | 'panel' | 'table' | 'list' | 'diff' | 'diagram'
  | 'choice' | 'permission' | 'status' | 'qr' | 'markdown' | 'surface' | 'link' | 'image'
  | 'page';

export interface ComponentBase {
  type: ComponentKind;
  title?: string;
  [k: string]: unknown;
}

export interface CodeComponent extends ComponentBase {
  type: 'code';
  text: string;
  language?: string;
}
export interface PanelComponent extends ComponentBase {
  type: 'panel';
  text: string;
}
export interface TableComponent extends ComponentBase {
  type: 'table';
  columns: string[];
  rows: Array<Array<string | number>>;
}
export interface ListComponent extends ComponentBase {
  type: 'list';
  /** a string, or `{title, caption?}` for a bold title with a muted caption */
  items: Array<string | { title: string; caption?: string }>;
  numbered?: boolean;
}
export interface DiffComponent extends ComponentBase {
  type: 'diff';
  text: string;
}
export interface DiagramComponent extends ComponentBase {
  type: 'diagram';
  boxes?: unknown[];
  text?: string;
  caption?: string;
}
export interface ChoiceComponent extends ComponentBase {
  type: 'choice';
  question?: string;
  /** `detail`: one or two lines explaining the option, drawn under its label */
  options: Array<{ key?: string; label: string; detail?: string; [k: string]: unknown }>;
}
export interface PermissionComponent extends ComponentBase {
  type: 'permission';
  question?: string;
  always_label?: string;
  always_allow?: boolean;
  always_allow_server?: boolean;
  [k: string]: unknown;
}
export interface StatusComponent extends ComponentBase {
  type: 'status';
  items?: unknown[];
  text?: string;
}
export interface QrComponent extends ComponentBase {
  type: 'qr';
  url: string;
}
export interface MarkdownComponent extends ComponentBase {
  type: 'markdown';
  text: string;
}
/** An extension surface, already resolved by the push path
 *  (`vori/extensions/surfaces_host.py`): `surface` is the slug it was
 *  rendered from, `doc` is the surface's own `<style>` and filled markup —
 *  the untrusted half of the sandboxed document — and `text` is the plain
 *  form of the same data, carried on every push so no render can lose it. */
export interface SurfaceComponent extends ComponentBase {
  type: 'surface';
  surface: string;
  doc: string;
  text: string;
}
export interface LinkComponent extends ComponentBase {
  type: 'link';
  url: string;
}

/** Already resolved by the push path (`vori/scratch_images.py`): `images`
 *  carry store ids and sizes, never paths; `text` is the plain form (paths
 *  and captions) the collapsed stub shows as its raw source. `compare` has
 *  exactly two entries, labelled. */
export interface ImageComponent extends ComponentBase {
  type: 'image';
  layout: 'single' | 'grid' | 'compare';
  images: Array<{ id: string; w: number; h: number; caption?: string; label?: string; group?: string }>;
  text?: string;
}

/** A stored scratchpad page (`vori/pages/`, htmlpad design §10.3): `page` is
 *  the store id the frame fetches the HTML by, `version` which one, and
 *  `text` the plain form (markdown, one heading per section) for the stub,
 *  the terminal and the fallback. The HTML itself never rides in state. */
export interface PageComponent extends ComponentBase {
  type: 'page';
  page: string;
  version: number;
  title: string;
  text: string;
}

export type Component =
  | CodeComponent | PanelComponent | TableComponent | ListComponent
  | DiffComponent | DiagramComponent | ChoiceComponent | PermissionComponent
  | StatusComponent | QrComponent | MarkdownComponent | SurfaceComponent
  | LinkComponent | ImageComponent | PageComponent;

/** One workflow proposed by an agent (workflow redesign plan §4.6, §5.3) —
 *  a row of `ext.workflow_proposals`. Stored outside the vault; it cannot
 *  run or be switched on. Times are epoch SECONDS (convert with `stampMs`).
 *  `by` is `lane:<label>` or `user`; `problems`/`warnings` are a check run
 *  at read time, so "passes every check" means `problems` and `warnings`
 *  are both empty now. */
export interface WorkflowProposalSummary {
  slug: string;
  name: string;
  task: string;
  by: string;
  proposed_at: number;
  updated_at: number;
  steps: number;
  warnings: string[];
  problems: string[];
  /** sha256 of the definition — what Accept must send back */
  hash: string;
  /** every agent, skill, workflow, surface and project it names */
  uses: Partial<Record<'agent' | 'skill' | 'workflow' | 'surface' | 'project', string[]>>;
}

/** `ext.workflow_proposal {slug}` — the review page's one read. */
export interface WorkflowProposal extends WorkflowProposalSummary {
  definition: Record<string, unknown>;
}
