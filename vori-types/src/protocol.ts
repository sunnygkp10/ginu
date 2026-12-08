/**
 * The wire protocol as `vori/state/server.py` and `vori/state/relay.py`
 * actually speak it. Where the architecture
 * document's §6.2 differs, the code wins.
 */

import type { Root, SliceName, Slices } from './schema';

// -- client → server ---------------------------------------------------------

export interface HaveMsg {
  type: 'have';
  versions: Partial<Root>;
  /** The `hello.server.boot` this client last saw. Slice versions are
   *  per-process counters that restart at 0, so `versions` is only a
   *  meaningful claim about the process that issued them; a server that
   *  sees a boot id other than its own (or none, from a client predating
   *  this key) ignores `versions` and sends the whole state. Absent on a
   *  first connect — there is nothing to protect yet. */
  boot?: string;
  /** "I understand diff patches" (2) and, as of proto 3, "and I stage
   *  `part`/`parts` on an oversized `ack`/`result` too" (remote-state-
   *  transport design §6.2, build L3). Absent means a bundle from before
   *  either change, and the server keeps sending whole frames for it —
   *  the phone's bundle deploys through vori-server's pipeline and the
   *  Mac through a session restart, so mixed pairs exist for days and
   *  this is the one place a capability flag is genuinely required. */
  proto?: 2 | 3 | 4;
  /** The interest set, repeated at reconnect (on-demand remote design §4):
   *  only sent once a previous `hello` advertised `features: ["scoped"]`. */
  want?: WantMsg;
}

/** "This is everything I want pushed beyond the always-on set" — replaces
 *  the whole interest set every time; the newest `seq` wins (design §2.2).
 *  Sent only to a server that advertised `features: ["scoped"]`. */
export interface WantMsg {
  type: 'want';
  seq: number;
  slices: string[];
  tails: { label: string; prio: 'focus' | 'prefetch' }[];
  visible: boolean;
}

/** The Mac applied (or already had) a `want`; the client re-sends otherwise. */
export interface WantAckMsg {
  type: 'want_ack';
  seq: number;
}

/** "I am behind on exactly this slice" (state-sync design §3.3). Sent by
 *  the client when a patch names a `from` it does not hold — never a
 *  re-attach, never a reset, never a word about any other slice. The
 *  server answers from its per-slice ring where it can and with a full
 *  replacement where it cannot. `have` remains the whole-connection
 *  handshake and the explicit resync; this is the repair for one slice. */
export interface SyncMsg {
  type: 'sync';
  slice: string;
  /** the version this client holds, or -1 for "never received" */
  have: number;
}

/** Liveness (both directions carry `t` for correlation). The server
 *  answers `ping` with `pong`; older servers ignore it, so the client
 *  arms its miss-counter only after the first pong ever arrives. */
export interface PingMsg {
  type: 'ping';
  t: number;
}

export interface PongMsg {
  type: 'pong';
  t?: number;
}

export interface ServerInfo {
  version: string;
  commit: string;
  machine: string;
  /** Per-PROCESS id, minted at `StateServer.__init__` — the one field
   *  here that changes across a restart of the same build. Absent from
   *  older servers, which is indistinguishable from "one server, never
   *  restarted" and treated as such. See `HaveMsg.boot`. */
  boot?: string;
  /** Short hash of the `vori-web` tree at the server's HEAD — unlike
   *  `commit` (whole-repo HEAD, shown in About), this only moves when
   *  something under `vori-web` itself changes, so a Python-only commit
   *  can't light the stale-bundle banner. Absent from older servers; an
   *  absent value must never be treated as a mismatch. */
  webTree?: string;
}

/** Acts are flat: `{type:'act', act:<name>, ...params, rid?}`. `rid` is a
 *  correlation id echoed on the ack — the server does NOT deduplicate. */
export type ActName =
  | 'say' | 'attach' | 'mic_mute' | 'speaker_mute' | 'pause' | 'pausereports'
  // the landing's Start button (app-owns-session steps 5/6): enters voice
  // and greets. Its own act rather than `speaker_mute {on:false}` —
  // entering a conversation is a different thing from unmuting one, and
  // only this door greets. Guard with useWired before offering it.
  | 'voice_enter'
  // the phone ending its own remote session — the act the disconnect button
  // sends, not the legacy `control`/`disconnect` frame it replaces
  | 'remote_disconnect'
  | 'task_queue' | 'task_run' | 'task_done' | 'task_reorder'
  | 'task_cancel' | 'task_resume' | 'task_show' | 'task_seen' | 'task_edit' | 'task_delete'
  | 'task_prompt' | 'task_comment' | 'task_category' | 'task_categories'
  | 'approve' | 'deny' | 'always'
  // the permission card's close (×) and its undo: hide / bring back a card
  // without answering it
  | 'permission_dismiss' | 'permission_reopen'
  // VS Code chat tabs (design §12): the id is the tab's label, minted once
  | 'ide_open' | 'ide_new_tab' | 'ide_set_model' | 'ide_rename' | 'ide_say' | 'ide_interrupt'
  | 'ide_close' | 'ide_alive' | 'ide_detach' | 'ide_focus' | 'set_ide_speak' | 'show_agent'
  | 'agent_send' | 'navigate_report' | 'page.player' | 'archived_list' | 'history_list'
  // pointing back at a page on screen (htmlpad §6.5): the anchor tapped or
  // selected in. Where the user scrolls rides the `browser:` marker instead (§8.6).
  | 'page.point'
  // the scene-cut video player voicing a recording in the browser itself
  | 'page.watch'
  // one archived/closed record by its run id — the log overlay opening
  // one run, without fetching the whole archive to find it
  // (remote-state-transport design §6.3)
  | 'archived_get'
  // a session slash command run from the browser's command bar — the same
  // registry the terminal's `/` menu renders (vori/commands.py)
  | 'session_command'
  // the browser's tour engine reporting the step it just rendered, so the
  // server can speak its lead and tell the brain where it is (vori/tours.py)
  | 'tour_step'
  | 'memory_search' | 'memory_read' | 'memory_delete' | 'memory_add'
  | 'set_voice' | 'play_sample' | 'set_speed' | 'set_tone' | 'set_eagerness'
  // Settings > Voice > Owner detection: the persisted switch, guided
  // recording, delete, and the on-screen-only near-miss notice
  | 'owner_set' | 'owner_enrol_start' | 'owner_enrol_cancel' | 'owner_enrol_close'
  | 'owner_delete_print' | 'owner_notice_dismiss'
  // one voiceprint per microphone: "was your first voiceprint recorded on this mic?"
  | 'owner_attribute_unknown'
  // the strictness slider: the acceptance line by hand, null to reset
  | 'owner_set_line'
  | 'reset_installation'
  // Settings > Permissions: standing grants. An ask-tier class is refused
  // unless `confirm: true` rides with it (vori/state/permsedit.py)
  | 'perm_grant_class' | 'perm_revoke_class' | 'perm_revoke_tool' | 'perm_revoke_server'
  | 'set_permission_mode' | 'set_agent_ceiling'
  | 'set_worker_cap'
  // the shared theme choice — one setting for the install, pushed to every screen
  | 'appearance_set_theme'
  // Settings > Shortcuts: store or clear one override. The server refuses an
  // unknown action id, a fixed row and a malformed chord (vori/keybindings.py)
  | 'set_keybinding' | 'reset_keybinding' | 'reset_all_keybindings'
  // the engine table (tasks.md §1.2): which platform, and per-tier
  // overrides — setting `alias` pins the row, an empty `alias` un-pins
  | 'set_engine_platform' | 'set_engine_row'
  // the auto-mapping fallback (tasks.md §1.4) — `force` is the refresh
  // button, no `force` is the page asking whether the CLI has moved on
  | 'engine_remap'
  // read-only installed/authentication probe for the supported CLIs
  | 'refresh_engine_status'
  // T3.7 — a fresh STT warm-up pass, right now, against whatever backend
  // is already loaded — the outcome lands on `machine.model_tier`
  | 'remeasure_model_tier'
  // Settings > Voice > Audio devices: one row's Check again / Forget. `key`
  // is the row's `key` from `machine.audio_devices` — an id pair, never a name
  | 'remeasure_audio_device' | 'forget_audio_device'
  // the echo re-check offer (`machine.echo_recheck`): Re-check / Not now
  | 'echo_recheck_accept' | 'echo_recheck_decline'
  // Settings > Voice > Devices and the quick picker: pick a microphone or a
  // speaker by its OS id (`machine.audio_choice` rows), null = follow the system
  | 'set_audio_device'
  | 'test_speaker'
  // opens that CLI's OWN sign-in in a new shell, and stands back — vori
  // never asks for, sees, stores or proxies the credential
  | 'cli_login'
  // the Workers tab's own inherit/override switch and per-tier platform
  // rows (dualstack) — mirrors set_engine_platform/set_engine_row's shape
  // but picks a PLATFORM per worker tier, not a model alias
  | 'set_worker_engine_override' | 'set_worker_engine_row'
  // one agent's model override (vori/agent_models.py): `{slug, platform,
  // model, always}` by id, and an empty `model` clears it back to the tier
  | 'set_agent_model'
  // Settings > Engine > Rules: one engine's
  // learned behaviour rules — the server's guard and cap refuse in words
  | 'runtime_rule_save' | 'runtime_rule_delete'
  // the first run (onboarding design §4.2). `onboarding_accept` is the
  // browser-tab half of the gate: on the desktop the shell writes the
  // record before a session exists, and these are what a plain tab
  // against a terminal-started session uses instead.
  // `onboarding_recheck` re-runs the prerequisite check and, when git
  // arrived since the last one, retries the vault boot on a thread — so
  // installing git with the screen open gives you memory without a
  // restart (ON-11).
  // `onboarding_engine` writes engine.platform through the same function
  // and the same refusal rule Settings › Engine uses. When the vault is
  // not up it keeps the answer in the first-run record and the boot
  // transfers it (ON-14).
  | 'onboarding_accept' | 'onboarding_decline' | 'onboarding_recheck'
  // the import three (§9.4–§9.5). All three answer at once and report
  // through `session.onboarding.scan` / `.import`: a scan reads files and
  // an import opens a git repository, neither of which may happen on the
  // connection's reader thread. `onboarding_import` with an empty
  // `items` is the screen's *Import nothing* — a choice, not a refusal.
  | 'onboarding_scan' | 'onboarding_import' | 'onboarding_import_revert'
  // `onboarding_step {step, state}` answers one step done or skipped —
  // skipped is a real answer, not a missing one. `onboarding_reporting`
  // is ON-5's off switch, shared by the gate's control and Settings ›
  // Data's row.
  | 'onboarding_engine' | 'onboarding_step' | 'onboarding_reporting'
  // ON-7 addendum: run this platform's install for a missing prerequisite
  // row (`id`: "git" | "cli") and report through `session.onboarding.install`
  // — same one-act-runs-on-a-thread shape as the import three. Windows
  // only, mac/Linux never show the button that would send this.
  | 'onboarding_install'
  | 'profile_set' | 'profile_delete' | 'profile_ask_set'
  | 'review_open' | 'review_file' | 'review_select' | 'review_rewrite'
  | 'review_accept' | 'review_abandon' | 'review_defer' | 'review_forget'
  | 'review_comment_add' | 'review_comment_edit' | 'review_comment_delete'
  | 'review_comments_done'
  | 'scratchpad_close'
  // The feedback sheet stays on the existing act path: Python alone can
  // read the eligible local logs and owns preview/edit/confirm end to end.
  | 'feedback_excerpt' | 'feedback_submit' | 'feedback_status'
  // the Work section's verbs (D9): one way to
  // change a project, shared by voice and screen
  | 'product_create' | 'project_create' | 'project_edit' | 'project_status' | 'section_write'
  | 'artifact_add' | 'artifact_edit' | 'artifact_delete' | 'artifact_verify'
  | 'archive' | 'delete'
  | 'set_active' | 'stage_review' | 'note_edit' | 'stage_accept'
  | 'stage_create' | 'stage_delete' | 'task_line_delete'
  | 'task_run_request'
  // the owned-work register's per-row remove control (0035): closes an
  // entry through the same `Session._stream_done` the CLI's
  // `work stream done <name> --judgement` reaches — file and slug kept,
  // reopenable with `own`. Not a `Work` verb (it is not in the group
  // above) — the register lives in vori/streams.py, threaded into this
  // command from session.py rather than called on `work` directly.
  | 'stream_done'
  // the Surfaces screen's own direct actions (extensions/24 surfaceui):
  // metadata only — enable/disable/delete, and a bare create (name +
  // use-when) for "+ new surface". Template/styles are conversation-only
  // (decision 12) and never reach this socket — the designer's own edits
  // land through `ext surface create|edit` on the taskctl socket instead.
  | 'surface_create' | 'surface_edit' | 'surface_enable' | 'surface_disable'
  | 'surface_delete'
  // the Agents "+ new agent" builder (extensions/14 agentswrite):
  // propose is task 12's draft-and-show step (no write), create is the
  // acceptance, delete is plain CRUD
  | 'agent_propose' | 'agent_create' | 'agent_delete' | 'agent_references'
  | 'agent_body_edit'
  // Triggers detail modal (extensions/40 triggerui): the audit button
  // (deferred from task 13) and the "view raw" YAML edit, the same
  // review-surface/lease mechanism `agent_body_edit` gives Agents
  | 'trigger_audit' | 'trigger_raw_edit'
  // extensions/41 (runhistory): the one phone exception (decision 17
  // §5.3) — the pause button on a failing-trigger row in the attention
  // panel. The engine's runtime pause, not a vault edit.
  | 'trigger_pause'
  // extensions/70 (workflowedit): the canvas's write door — one generic
  // act carrying `action` (`"edit"`, `"step-add"`, `"step-edit"`,
  // `"step-delete"`, `"step-move"`, `"connect"`, `"disconnect"`,
  // `"input-add"` etc, `"trigger-set"`, `"trigger-clear"`, `"enable"`,
  // `"disable"`, `"delete"` — the full `workflow-` suffix set
  // `vori/extensions/verbs.py::_workflow_action` answers to, minus the
  // leading `workflow-`) rather than twenty act names, mirroring why that
  // dispatcher itself is one function and not a tuple per verb.
  | 'workflow_verb'
  // extensions/B3 (integrationsdoor): the Integrations screen's write door
  // — the same generic shape, straight through to `on_ext` as
  // `integration-<action>`. It carries a definition, including its
  // credential SLOTS, and never a credential VALUE — the server refuses
  // one under every spelling, whichever door it came from.
  // Never punctuate a comment in this union with a semicolon —
  // `vori-types/generate.py` reads the union with a non-greedy match up
  // to the first one, so it would silently truncate the list this file
  // is checked against Python with, and every act below it would read as
  // missing.
  | 'integration_verb'
  // extensions/T1 (triggerdoor): the Triggers screen's write door — the
  // same generic shape, straight through to `on_ext` as `trigger-<action>`.
  | 'trigger_verb'
  // extensions/T2 (hookui, task 46): the Hooks screen's write door — the
  // same generic shape, straight through to `on_ext` as `hook-<action>`.
  | 'hook_verb'
  // updates-and-distribution §2.5: the on-demand version check, and the
  // only thing onboarding's native "check for update" menu item reaches.
  // No params — the request the session then makes carries no version, OS
  // or architecture either.
  | 'update_check'
  // §4.4 FR-11: hide the indication for one exact version. Refused in
  // words for anything that is not the version currently on offer.
  | 'update_dismiss'
  // service-notice plan: close means acknowledged. The id is stored on this
  // install and never shows again, while a new id shows. Refused in words
  // for an id the slice is not showing.
  | 'notice_dismiss'
  // attention redesign §4.5: the panel closes a stored item. Live gates
  // (perm:…, consent:…) are not items here and are refused in words.
  | 'attention_resolve' | 'attention_drop' | 'attention_snooze' | 'attention_acknowledge'
  // §4.5 FR-9: the one auto-update switch, written to the vault.
  | 'update_set_auto'
  // §4.5 FR-8: the consent boundary. It does not download — a yes comes
  // back carrying the Tauri event the desktop shell acts on.
  | 'update_fetch'
  // §5.1: the shell's answer coming back. The Tauri side has no socket to
  // the session, so the page bridges both directions and the download's
  // outcome returns as an act.
  | 'update_stage';

export type ActParams = {
  /** `help`: an Ask vori turn's structured context (in-app help §6) —
   *  `{surface}` or `{article, block?}`, bare ids; a malformed one is
   *  refused. Never in `text`, so it cannot show or be forged by typing. */
  say: { text: string; help?: { surface: string } | { article: string; block?: string } };
  /** a file the browser POSTed to /attach — host path + original name */
  attach: { path: string; name: string };
  /** the creation door. `project` binds the card to a line of that
   *  project's tasks.md: `task_line_id`, or a `title` naming exactly one
   *  OPEN line there — anything else is refused, and the refusal names the
   *  open lines. No `project` files a loose task, a declared choice with no
   *  extra argument (task-core-design.md §A). */
  task_queue: {
    title: string; prompt?: string; label?: string;
    executor?: string; priority?: string; source?: string; due?: string;
    project?: string; task_line_id?: string;
  };
  task_run: { label: string };
  task_done: { label: string };
  task_reorder: { label: string; sort_key: number };
  task_cancel: { label: string };
  task_resume: { label: string };
  task_show: { label: string };
  /** the detail popup opened on a closed task — writes seen_at */
  task_seen: { label: string };
  /** amends a QUEUED task's own brief in place; every field left out is
   *  left alone. Refused, loudly, on anything running or already closed. */
  task_edit: {
    label: string; title?: string; prompt?: string;
    role?: string; priority?: string; project?: string; due?: string;
    /** requirement A holds at this door too: moving a queued card ONTO a
     *  project must name which of that project's open tasks.md lines it
     *  is. Omit it and the card's title has to resolve to exactly one
     *  open line, or the edit is refused with the open lines listed. */
    task_line_id?: string;
  };
  /** drops the record from the board — never its branch or worktree.
   *  Refused, loudly, on a task with a live process. */
  task_delete: { label: string };
  /** the untruncated brief, read off disk — the agents slice's own
   *  `task` field is clipped to 400 chars for broadcast; the edit form
   *  needs the whole thing so saving never clips it further. Replies with
   *  `data: { prompt: string }`. */
  task_prompt: { label: string };
  mic_mute: { on: boolean };
  speaker_mute: { on: boolean };
  /** the manual pause: its own switch, never mode */
  pause: { on: boolean };
  /** reports-paused — the same
   *  shape as `pause` above, for a switch that never touches the mic or the
   *  speaker. It silences vori's own unprompted reports; a parked permission
   *  ask and an escalation still speak, which is the whole point of it being
   *  a separate switch rather than a quieter `pause`. */
  pausereports: { on: boolean };
  /** no params: the session being ended is the one this act arrived on */
  remote_disconnect: Record<string, never>;
  approve: Record<string, never>;
  deny: Record<string, never>;
  always: { scope?: 'server' | 'tool' };
  agent_send: { label: string; text: string };
  /** the folder's tabs, minting the first when there are none; replies
   *  `data: { folder, tabs: IdeTabRow[], active? }`. A `tab_id` that is not
   *  one of the folder's open tabs REFUSES — never a guess, never a mint. */
  ide_open: { folder: string; tab_id?: string };
  /** replies `data: { folder, tab: IdeTabRow, tabs: IdeTabRow[] }` */
  ide_new_tab: { folder: string; model?: string };
  /** a picker entry; another platform after the first turn refuses */
  ide_set_model: { tab_id: string; model: string; effort?: string; platform?: string };
  ide_rename: { tab_id: string; title: string };
  /** typed into one tab's composer; never the main conversation's input */
  ide_say: { tab_id: string; text: string };
  ide_interrupt: { tab_id: string };
  /** mid-turn refuses unless `stop` is true (Stop and close) */
  ide_close: { tab_id: string; stop?: boolean };
  /** this VS Code window is open on `folder`; sent every ~15 s. No beat for a while and the engine closes the folder's chats */
  ide_alive: { win: string; folder: string };
  /** this window is going away: its lease ends now (a reload re-attaches within seconds) */
  ide_detach: { win: string };
  /** the window's focus and the tab in front; `ts` is epoch ms, stamped by the extension */
  ide_focus: { focused: boolean; tab: string | null; ts: number };
  /** whether VS Code tab replies are spoken aloud */
  set_ide_speak: { value: boolean };
  /** open a lane's or tab's agent panel in the app, by label */
  show_agent: { label: string };
  navigate_report: { view: string };
  /** the recorded explainer's transport (htmlpad 14.3): one act per press;
   *  `t` is seconds or a chapter id. The control shows `session.player`. */
  'page.player': { cmd: 'play' | 'pause' | 'seek' | 'stop'; t?: number | string; id?: string };
  /** htmlpad §6.5: an anchor id of the page on screen, checked on the Mac
   *  against that page's manifest; nothing else the frame said is sent. */
  'page.point': { page: string; id: string; how: 'tap' | 'select' };
  /** the video player (vori-web/src/pages/video) is playing a recording in
   *  the browser: the Mac's own playback steps aside, and `say`, the
   *  sentence being voiced, is filed as possible echo. Never starts anything. */
  'page.watch': { id: string; playing: boolean; say?: string };
  /** paginated (remote-state-transport design §6.3): `page` is 0-based,
   *  `size` defaults to 50 server-side when omitted — a caller that sends
   *  neither still gets a bounded first page, never an error. Replies with
   *  `data: { rows, page, size, total }`. */
  archived_list: { page?: number; size?: number };
  /** everything closed, ticked `done` reminders included — `archived_list`
   *  deliberately excludes those, because the Archive tab promises RUNS and
   *  a ticked reminder never ran (`TaskStore.history_list`). Paginated the
   *  same way as `archived_list`, plus an optional comma-separated
   *  `project` filter (same vocabulary as the `?project=` URL param)
   *  applied before paging. Replies with
   *  `data: { rows, page, size, total, projects }`, `projects` being every
   *  slug in the unfiltered set, for the filter picker. */
  history_list: { page?: number; size?: number; project?: string;
    /** awaiting_review | merged | failed | reminders (comma list ok), applied before paging */
    status?: string;
    /** category tags, comma list; `none` means untagged */
    category?: string };
  /** a single closed record by the id `AgentsScreen.runId()` computes
   *  (`run_id`, or `label@spawned_at` for a run_id-less legacy record) —
   *  the log overlay's own door, so opening one run never fetches the
   *  whole archive to find it. Replies with `data` being the record, or
   *  `ok: false, why: 'not found'`. */
  archived_get: { run_id: string };
  /** `name` without the slash; `arg` is everything after the first space,
   *  unparsed — a slash command takes one string ("open two hours"). */
  session_command: { name: string; arg?: string };
  /** one rendered tour step: `nonce` is the run, `step` 0-based. `lead`
   *  is spoken verbatim; `info` is the full panel text, context only. */
  tour_step: {
    nonce: string; step: number; total: number; title: string; lead: string;
    next_title?: string; info?: string; ask?: string;
  };
  memory_search: { q: string };
  memory_read: { name: string };
  memory_delete: { name: string; line: number };
  memory_add: { name: string; text: string };
  set_voice: { voice: string };
  play_sample: { voice: string };
  set_speed: { delta: 1 | -1 };
  set_tone: { tone: 'warm' | 'professional' | 'eager' };
  set_eagerness: { value: number };
  owner_set: { enabled: boolean };
  owner_enrol_start: Record<string, never>;
  owner_enrol_cancel: Record<string, never>;
  owner_enrol_close: Record<string, never>;
  /** `key_id` of the row to delete (`OwnerState.prints`). An older client
   *  sends none, which deletes the only print and refuses among several. */
  owner_delete_print: { key_id?: string };
  owner_attribute_unknown: Record<string, never>;
  /** The acceptance line, `OwnerState.line.min`..`max`; null returns to the
   *  automatic line. Applies on the next utterance. */
  owner_set_line: { value: number | null };
  owner_notice_dismiss: Record<string, never>;
  reset_installation: Record<string, never>;
  perm_grant_class: { cls: string; confirm?: boolean };
  perm_revoke_class: { cls: string };
  perm_revoke_tool: { tool: string };
  perm_revoke_server: { server: string };
  /** permission modes §7.2: read_only | ask | edit | full_auto */
  set_permission_mode: { mode: string };
  /** §3.2: a user agent's ceiling; "" = its mandate's default */
  set_agent_ceiling: { slug: string; ceiling: string };
  set_worker_cap: { value: number };
  /** `chord: null` is an explicit unbind; an omitted `chord` is refused. */
  set_keybinding: { id: string; platform: 'mac' | 'win' | 'linux'; chord: string | null };
  reset_keybinding: { id: string };
  reset_all_keybindings: Record<string, never>;
  set_engine_platform: { platform: string };
  /** `alias` omitted leaves the pin alone (only `pinned` changes, if
   *  given); `alias: ''` clears the override and un-pins; any other
   *  `alias` sets it and pins the row. The ack's `data.warning`, when
   *  present, is the cost warning (AG-10) — informational, never a
   *  reason the act failed. `effort` changes only reasoning; an empty string
   *  restores the adapter default without touching the alias or pin. */
  set_engine_row: { tier: string; alias?: string; pinned?: boolean; effort?: string };
  /** Returns as soon as the pass is handed to a thread — the outcome
   *  arrives on `settings.engine.mapping`, never in this ack. `force`
   *  maps whatever the CLI's version says; without it nothing happens
   *  unless that version has moved past the stored mapping's. */
  engine_remap: { force?: boolean };
  refresh_engine_status: Record<string, never>;
  /** Refused (ok=false) in a text-mode session — nothing was ever loaded
   *  to re-measure. Otherwise returns as soon as the pass is handed to a
   *  thread; the result lands on `machine.model_tier`, never in this ack. */
  remeasure_model_tier: Record<string, never>;
  /** Refused (ok=false, reason in the ack) for any key but the device pair in
   *  use, for a pair that needs no check, and while another check runs.
   *  Otherwise returns as soon as the check is handed to a thread — the row's
   *  `checking` flag, then its result or `error`, arrive on
   *  `machine.audio_devices`, never in this ack. */
  remeasure_audio_device: { key: string };
  /** Answer the open echo re-check offer. Refused when none is open. */
  echo_recheck_accept: Record<string, never>;
  echo_recheck_decline: Record<string, never>;
  /** Clears every stored echo check for that pair, so it is measured again
   *  the next time it is used. Refused for a key with nothing stored, and
   *  while a check is running. */
  forget_audio_device: { key: string };
  /** Stores the pick and, if it moves the pair in use, switches on a thread:
   *  returns at once, and `machine.audio_choice.switching` is set until the
   *  rebuild ends. Refused for an unknown kind, an id not in that direction's
   *  current list (never matched by name), and while `blocked` is set. Under
   *  a phone session the pick is saved and nothing is torn down. */
  set_audio_device: { kind: 'input' | 'output'; id: string | null };
  /** Plays a short two-note test tone on the output in use and returns at
   *  once. Refused, with a sentence, under a phone session, while a device
   *  switch runs, while `blocked` is set, while vori is speaking, before an
   *  output is open, and inside a short cooldown after a press. */
  test_speaker: Record<string, never>;
  /** on = the per-tier rows below actually take effect; off (the default)
   *  = every tier inherits the CLI platform above, live. Off does not
   *  clear the stored rows — turning it back on restores them. */
  set_worker_engine_override: { override: boolean };
  /** `platform` empty clears that tier's row back to inherited; a named
   *  one is refused the same way `set_engine_platform` refuses an
   *  unregistered or bridgeless choice — a row can never point at a
   *  platform that cannot actually run. */
  set_worker_engine_row: { tier: string; platform?: string };
  /** an empty `model` clears the override; `always: true` is only sent
   *  after the screen's explicit confirmation */
  set_agent_model: { slug: string; platform?: string; model?: string; always?: boolean };
  /** add a rule (no `id`) or replace one's text; a saved rule becomes the
   *  user's own, which the dreamer never changes. Refused, with the reason,
   *  past the cap or when the text touches permissions or safety. */
  runtime_rule_save: { engine: string; text: string; id?: string };
  runtime_rule_delete: { engine: string; id: string };
  /** Returns as soon as the check is handed to a thread — the answer
   *  arrives on the `updates` slice, never in this ack. A second press
   *  while one is in flight is refused in words rather than queued. */
  update_check: Record<string, never>;
  /** the exact version being waved away — anything other than the current
   *  `latest` is refused, so a stale click cannot hide a version the
   *  person never saw. 0.2.1 is a different string and re-raises on its
   *  own, which is why there is no "dismiss forever". */
  update_dismiss: { version: string };
  /** the notice's `id`; stored in `local.json`, mirrored to the slice */
  notice_dismiss: { id: string };
  /** a stored attention item's `att_` id; `note` says how the user knows (a
   *  default is written when absent) */
  attention_resolve: { id: string; note?: string };
  /** "Not needed": drops the item and asks for nothing more */
  attention_drop: { id: string; note?: string };
  /** hidden until `until` (epoch seconds, in the future) */
  attention_snooze: { id: string; until: number };
  /** only for an item of kind `acknowledge` */
  attention_acknowledge: { id: string };
  /** `settings.updates.auto_update`. on = fetched in the background and
   *  applied at the next restart, told after the fact; off = vori asks,
   *  and no answer is not consent. */
  update_set_auto: { on: boolean };
  /** the install's one theme: a palette id, `system` or `system:<family>`. */
  appearance_set_theme: { theme: string };
  /** consent, and nothing else: the ack's `data` carries `{ event,
   *  version }` and the desktop shell does the downloading. Refused in
   *  words when the version is not the one on offer, when nothing is on
   *  offer for this machine, or when a fetch is already under way. */
  update_fetch: { version: string };
  /** `idle | fetching | ready | failed`, from the shell. `error` is the
   *  refusal in words on a `failed`; a failure with no reason still gets
   *  one rather than stalling silently. */
  update_stage: { stage: string; error?: string };
  /** which CLI to sign in to — `claude` or `codex`. The ack's `why`
   *  carries what to do next (which shell it opened in, or the command to
   *  run by hand when there is no shell layer). */
  cli_login: { platform: string };
  profile_set: { key: string; value: string };
  profile_delete: { key: string };
  profile_ask_set: { mode: 'on' | 'later' | 'never' };
  /** the server reads `agent` (session.py review_open) */
  review_open: { agent: string };
  review_file: { path: string };
  review_select: Record<string, unknown>;
  review_rewrite: Record<string, unknown>;
  review_accept: { summary?: string };
  review_abandon: Record<string, never>;
  /** "not now" — parks the review, undecided, on the durable pending list */
  review_defer: Record<string, never>;
  /** the chip row's × — `key` is the parked review's own identity (the
   *  same string review_defer's chip carries). Refuses an open review. */
  review_forget: { key: string };
  /** padcomments: a typed comment or a flag on a span of the open review.
   *  `quote` is the first ~120 characters of the selection, kept for the
   *  drift check. The ack's `data.id` is the minted `cm_<n>`. */
  review_comment_add: {
    path: string; start: number; end: number;
    kind: 'comment' | 'flag'; text: string; quote?: string;
  };
  review_comment_edit: { id: string; text: string };
  review_comment_delete: { id: string };
  /** the user has finished commenting — pushes the one "walk through them" note */
  review_comments_done: Record<string, never>;
  /** the permission card's × — hides it, answers nothing. `request_id`
   *  names the card; `agent` is the fallback for an entry without one. */
  permission_dismiss: { request_id?: string; agent?: string };
  permission_reopen: { request_id?: string; agent?: string };
  /** padclose: the manual × — `opened_at` is what the browser last saw,
   *  so a push that races the close wins server-side. */
  scratchpad_close: { opened_at: number };
  product_create: {
    name: string; description?: string;
    artifacts?: Array<{ kind: string; identity: string; name?: string; url?: string; description?: string; custom_type?: string }>;
    build_test?: string; guidelines?: string;
  };
  project_create: { name: string; product?: string; problem?: string };
  /** scope = products/<slug> | projects/<slug>; file = the note or a stage */
  section_write: { scope: string; file: string; content: string; expected_hash?: string | null };
  artifact_add: {
    product: string; kind: string; identity: string; path?: string;
    name?: string; url?: string; description?: string; custom_type?: string;
  };
  artifact_edit: {
    product: string; identity: string; kind?: string; new_identity?: string; path?: string | null;
    name?: string | null; url?: string | null; description?: string | null; custom_type?: string | null;
  };
  artifact_delete: { product: string; identity: string };
  /** the explicit retry of a verification — blank identity = the whole
   *  product. The only user-facing way a check starts other than adding
   *  or editing one: nothing verifies on a page load or a poll. */
  artifact_verify: { product: string; identity?: string };
  project_edit: { slug: string; name?: string | null; product?: string | null; problem?: string | null };
  project_status: { slug: string; status: 'active' | 'complete' | 'cancelled' | 'archived' };
  archive: { scope: string; archived?: boolean };
  /** scope-deep: the note, the stage files, the learned entries — one commit */
  delete: { scope: string };
  set_active: { project: string };
  stage_review: { project: string; stage: string };
  /** accept a stage file (or `accepted: false` to reopen it). Refuses a
   *  missing file, a closed project and a file open in the review
   *  scratchpad. Accepting `tasks` files the open lines as board cards. */
  stage_accept: { project: string; stage: string; accepted?: boolean };
  /** write a starter file for a stage that does not exist. Replies
   *  `data: { result: <vault path> }`. Refuses an existing file or a closed project. */
  stage_create: { project: string; stage: string };
  /** remove one stage file (and its accepted mark) as one vault commit.
   *  Refuses `tasks` while the board holds open cards for the project, and a
   *  file open in the review scratchpad. */
  stage_delete: { project: string; stage: string };
  /** delete one task row from tasks.md by `task_line_id` (one vault commit).
   *  NOT `task_delete`, which is the board's by-label act. Refuses a row whose
   *  board card is running/spawned/blocked. Replies with the Undo payload:
   *  restore with `section_write` of `previous_content`, `expected_hash:
   *  content_hash`. */
  task_line_delete: { project: string; task_line_id: string };
  /** Run / Run next, THROUGH Ginu: delivers a bracketed note (project, task
   *  line, stated dependencies) to the main conversation instead of spawning;
   *  Ginu decides to run, queue or park it. Replies `data: { status:
   *  'sent_to_ginu' | 'already_sent', title, dependencies: string[] }`. The
   *  outcome shows later as the row's board state. Refuses a stale id, a done
   *  row, a closed project, a row already running. */
  task_run_request: { project: string; task_line_id: string };
  /** a note on a task, any state; a queued agent task hands its comments to
   *  the agent with the brief when it runs. Replies `{comment}`. */
  task_comment: { label: string; text: string };
  /** a person's category tag on a task (never overwritten by the janitor);
   *  an empty category clears it */
  task_category: { label: string; category: string };
  /** the category list; replies `{categories}` */
  task_categories: Record<string, never>;
  /** the definition note itself on the review surface with the lease */
  note_edit: { scope: string };
  /** `name` is the stream's slug or name — either resolves. Always closes
   *  as a judgement call (0035): the receipt is announced once, and
   *  `own` puts it back if the click was wrong. */
  stream_done: { name: string; why?: string };
  /** name + use-when only — never template or styles. Replies with
   *  `data: { slug: string }` so the caller can navigate into the
   *  designer for the surface it just created. */
  surface_create: { name: string; use_when?: string };
  /** metadata only (name, use-when) — never template or styles */
  surface_edit: { slug: string; name?: string; use_when?: string };
  surface_enable: { slug: string };
  surface_disable: { slug: string };
  surface_delete: { slug: string };
  /** the draft-and-show step (task 12) — never writes. Replies with
   *  `data: { status: 'proposed', name, use_when, body, tier, mandate, slot }`. */
  agent_propose: { name: string; description?: string };
  /** the acceptance — always `accepted=true` server-side; the screen
   *  gates on its own use-when being accepted before ever calling this.
   *  Replies with `data: { slug: string }`. */
  agent_create: {
    name: string; use_when: string; tier?: string; mandate?: string;
    products?: string[]; tools?: string[]; integrations?: string[];
    skills?: string[]; body?: string;
    /** permission modes §3.2: "" = the mandate's default */
    ceiling?: string;
  };
  agent_delete: { slug: string };
  /** called before the delete confirmation (task 14's references seam).
   *  Replies with `data: { refs: string[] }` — always `[]` today, since no
   *  kind can reference an agent yet. */
  agent_references: { slug: string };
  /** "edit ›" on the detail screen — opens the SAME review-surface/lease
   *  mechanism `note_edit` gives Work's editable prose, against the
   *  agent's own file. Renders wherever this page's scratchpad panel is
   *  mounted; accept commits it. */
  agent_body_edit: { slug: string };
  /** the audit header button — a cross-area pass (`vori/extensions/audit.py`),
   *  never per-trigger. Findings render as a pushed markdown component on
   *  the scratchpad; the ack itself just confirms it ran. */
  trigger_audit: Record<string, never>;
  /** "view raw" on the detail modal — opens the SAME review-surface/lease
   *  mechanism `agent_body_edit` gives Agents, against the trigger's own
   *  `extensions/triggers/<slug>.yaml`. */
  trigger_raw_edit: { slug: string };
  trigger_pause: { slug: string };
  /** the canvas's own write door (extensions/70 `workflowedit`) — passed
   *  straight through to `on_ext` as `workflow-<action>`, so its shape is
   *  whatever that sub-verb needs (`vori/extensions/workflow_verbs.py`):
   *  `slug` names the workflow; `step_id`/`patch`/`step`/`after`/`from`/
   *  `to`/`name`/`spec`/`trigger`/`inputs`/`fields` cover the rest,
   *  depending which one `action` names. Replies with `data: {item?}` —
   *  the updated row/definition `WorkflowVerbs` itself returns. */
  workflow_verb: {
    action: string;
    slug?: string;
    step_id?: string;
    patch?: Record<string, unknown>;
    step?: Record<string, unknown>;
    after?: string | null;
    from?: string;
    to?: string;
    name?: string;
    spec?: Record<string, unknown>;
    trigger?: Record<string, unknown> | null;
    inputs?: Record<string, unknown>;
    fields?: Record<string, unknown>;
    /** `proposal-accept`: the `hash` the review page showed
     *  (`WorkflowProposal.hash`); a mismatch refuses with "this proposal
     *  changed, review it again". */
    hash?: string;
    /** `pause`, `resume`, `cancel`, `note`: which run */
    run_id?: string;
    /** `run`: who started it — the screen sends "screen" */
    by?: string;
    /** `pause`: stop the step in flight part-way (its branch kept)
     *  instead of holding after it */
    now?: boolean;
    /** `resume`: the step to carry on from */
    next_step?: string;
    /** `cancel`: why, in words; `proposal-reject`: optional one-line
     *  reason, sent to the task's news */
    reason?: string;
  };
  /** the Integrations list/detail write door (extensions B3
   *  `integrationsdoor`) — passed straight through to `on_ext` as
   *  `integration-<action>`, so `action` is one of `create`, `edit`,
   *  `delete`, `enable`, `disable`. `fields` is a whole definition,
   *  `patch` a partial one; both may declare credential SLOTS
   *  (`secrets: [{key, env_var, required, hint}]`) and neither may carry
   *  a credential value — the server refuses `value`/`secret`/`token`/
   *  `credential`/`password`/`arg` by name. A value is pasted into the
   *  detail modal's own field, which does not use this act. Replies with
   *  `data: { item? }` — the stored row. */
  integration_verb: {
    action: string;
    slug?: string;
    fields?: Record<string, unknown>;
    patch?: Record<string, unknown>;
  };
  trigger_verb: {
    action: string;
    slug?: string;
    fields?: Record<string, unknown>;
    patch?: Record<string, unknown>;
  };
  hook_verb: {
    action: string;
    slug?: string;
    fields?: Record<string, unknown>;
    patch?: Record<string, unknown>;
  };
  /** the first run (onboarding design §4.2). `ActParams` has to cover
   *  every `ActName` or `ActMsg<K>` will not index it, which is why the
   *  gate three are here beside the import three rather than only the
   *  acts this file's author added. */
  onboarding_accept: {
    terms_version: string; terms_sha256: string;
    privacy_version: string; privacy_sha256: string;
    reporting_enabled: boolean; disclosure_version: string;
  };
  onboarding_decline: Record<string, never>;
  /** `manual` only from the Re-check button, never the screen's poll: a
   *  press also lifts any "no" given to a just-in-time install. */
  onboarding_recheck: { manual?: boolean };
  /** the folders the user explicitly chose (ON-18) — the CLI homes are
   *  the session's to resolve and are never sent from the page. */
  onboarding_scan: { roots: string[] };
  /** item ids from the last scan. An empty list is *Import nothing*. */
  onboarding_import: { items: string[] };
  /** `source.ref` of the import to undo — `import:<id>`. */
  onboarding_import_revert: { ref: string };
  /** ON-14: which CLI vori talks through. */
  onboarding_engine: { platform: string };
  /** One step answered. `skipped` is a real answer, not a missing one
   *  (ON-44) — the step names are `record.STEPS` on the session side. */
  onboarding_step: { step: string; state: 'done' | 'skipped' };
  /** ON-5's off switch, shared by the gate's control and Settings › Data. */
  onboarding_reporting: { enabled: boolean };
  /** ON-7 addendum: `id` is a prerequisite row id ("git" | "cli"). */
  onboarding_install: { id: string };
  /** the landing's Start button (onboarding §4.5, ON-43). No parameters —
   *  the door takes no argument, and every `ActName` must appear here or
   *  `ActMsg<K>` cannot index this type at all. */
  voice_enter: Record<string, never>;
  feedback_excerpt: {
    action: 'build' | 'remove' | 'narrow' | 'confirm';
    line?: number;
  };
  feedback_submit: {
    /** not `type`: the act frame's own `type` is 'act' and a param of that
     *  name would overwrite it on the wire. */
    kind: 'bug' | 'feature' | 'feedback';
    title: string;
    text: string;
    include_log?: boolean;
    /** optional reply address, signed-out reporters only; Python drops it
     *  when a session is held. Never required. */
    contact_email?: string;
  };
  /** Delivery state of a submitted report, by its reference: the sheet polls
   *  this so "Queued" can become "Sent". Absent on an older backend. */
  feedback_status: { reference: string };
};

export type ActMsg<K extends ActName = ActName> = {
  type: 'act';
  act: K;
  rid?: string;
} & ActParams[K];

// -- server → client ---------------------------------------------------------

export interface HelloMsg {
  type: 'hello';
  root: Partial<Root>;
  state: Partial<{ [K in SliceName]: Slices[K] }>;
  /** Capability lists — present once the pass-one `hello` change is live;
   *  absent from older servers, and the client must tolerate that. */
  acts?: string[];
  streams?: string[];
  /** query names this server dispatches (memory spec §9.2); absent from
   *  older servers */
  queries?: string[];
  /** version/build/machine for the About strip; absent from older servers */
  server?: ServerInfo;
  /** Slices too big to ride inside `state`, named with the version they
   *  will have reached once the frames behind this hello have landed
   *  (state-sync design §3.6). The hello itself stays a few KB; the heavy
   *  slices arrive immediately after, as diffs off the ring or as parts.
   *  Absent from older servers, which put everything in `state`. */
  follows?: Partial<Root>;
  /** Behaviours this server offers, additively. `scoped` = it takes a
   *  `want` frame and only pushes what is wanted (on-demand remote design
   *  §6). Absent from older servers: the client then sends no `want`. */
  features?: string[];
}

/** Capability lists changing after a `hello` already went out (windows
 *  sign-in diagnosis, "Fix direction"): `attach_registry` wiring a surface
 *  in later — `account`, `shell`, the avatar block — broadcasts the full
 *  current `acts`/`queries` lists so a page that connected before the
 *  wiring finished catches up without needing to reconnect. Always a
 *  superset of what the client already held, same as `HelloMsg`'s. */
export interface CapsMsg {
  type: 'caps';
  acts?: string[];
  queries?: string[];
}

/**
 * A patch is a full-slice replacement when `from` is ABSENT and a diff
 * when it is present (state-sync design §3.3). That asymmetry is the
 * whole compatibility story: an old server never sends `from`, an old
 * client never reads it, and `data` means exactly what it always meant.
 *
 * Diff sections are the shapes `vori-web/src/store/diff.ts` applies, and
 * every one of them is optional — an empty section is never sent, and a
 * flush whose snapshot is byte-identical to the last one emits no frame
 * at all.
 */
export interface PatchMsg {
  type: 'patch';
  slice: SliceName;
  version: number;
  /** present on a full replacement (and on every part of one) */
  data?: Record<string, unknown>;
  /** the version this diff was computed against; absent = full slice */
  from?: number;
  /** level-2 adds and changes, keyed by level-1 field then entity key */
  set?: Record<string, Record<string, unknown>>;
  /** level-2 removals */
  del?: Record<string, string[]>;
  /** level-1 fields replaced whole */
  replace?: Record<string, unknown>;
  /** level-1 fields that went away */
  drop?: string[];
  /** the bounded-log rule; `drop_head` applies first, then `edit`
   *  (`{index: item}`, indexed in the retained list), then `append` */
  list?: Record<string, { drop_head?: number; append?: unknown[]; edit?: Record<string, unknown> }>;
  /** 1-based part index of a full replacement split at PART_MAX (8 KB).
   *  The client stages parts and commits the slice on the last one, so a
   *  board never paints half a registry. */
  part?: number;
  parts?: number;
  /** For a level-1 LIST field split across parts (parts.py `split()`): the
   *  half-open index range `[from, to)` this part's array covers, out of
   *  `total` items overall. Only present on a part whose `data` carries a
   *  chunked list; absent for a dict/scalar field, which merges key-wise
   *  or replaces as usual. The client MUST concatenate ranges in part
   *  order rather than replace, or it ends up holding only the last
   *  chunk. */
  lists?: Record<string, { from: number; to: number; total: number }>;
}

export type StreamKind = 'level' | 'tail' | 'line' | 'tool' | 'shell' | 'pairing' | (string & {});

export interface StreamMsg {
  type: 'stream';
  kind: StreamKind;
  payload: Record<string, unknown>;
}

export interface LevelPayload {
  activity: string;
  in: number;
  out: number;
  detail?: string;
  spoken?: number;
  /** Microphone peak since the last tick (linear RMS 0–1); null while a phone holds the audio. */
  mic?: number | null;
}

export interface TailPayload {
  label: string;
  line: string;
}

/** `{}` (both fields absent) means no pairing is live right now — off,
 *  claimed, or timed out. Never replayed to a late `hello` and never a
 *  slice field (ruling 3, decision 0026): the token exists on screen and
 *  in memory only, for as long as the server keeps re-sending it. */
export interface PairingPayload {
  url?: string;
  passcode?: string;
}

export interface LinePayload {
  kind: string;
  text: string;
}

export interface AckMsg {
  type: 'ack';
  act: string;
  ok: boolean;
  why: string;
  rid?: string;
  data?: unknown;
  /** An oversized `data` split the way a full slice is (`parts.py
   *  split_reply()`, design §6.2): every part repeats `act`/`ok`/`why`/
   *  `rid`, and the client stages by `rid` — never sent to a client whose
   *  `have` claimed `proto < 3`. */
  part?: number;
  parts?: number;
  /** As `PatchMsg.lists`: a level-1 LIST field of `data` split across
   *  parts, concatenated in part order rather than merged or replaced. */
  lists?: Record<string, { from: number; to: number; total: number }>;
}

/** Queries (memory spec §9.2): request/response over the same socket —
 *  idempotent, cacheable, freely retried. Own message type so reconnect
 *  logic can tell them from acts without inspecting names. */
export interface QueryMsg {
  type: 'query';
  id: string;
  name: string;
  params: Record<string, unknown>;
}

export type QueryErrorCode =
  | 'not_found' | 'conflict' | 'invalid' | 'unavailable' | 'internal';

export interface ResultMsg {
  type: 'result';
  id: string;
  ok: boolean;
  data?: unknown;
  error?: { code: QueryErrorCode; message: string };
  /** As `AckMsg.part`/`parts`/`lists` — same split, staged by `id`. */
  part?: number;
  parts?: number;
  lists?: Record<string, { from: number; to: number; total: number }>;
}

/** F8: the Mac's 1 Hz heartbeat on the live lane (remote peers only). Its
 *  AGE is the phone's staleness signal; an old Mac never sends one. */
export interface LiveTickMsg {
  type: 'live';
  behind_s: number;
  queued: number;
}

export type ServerMsg =
  | HelloMsg | PatchMsg | StreamMsg | AckMsg | PongMsg | ResultMsg | CapsMsg
  | LiveTickMsg | WantAckMsg;
export type ClientMsg = HaveMsg | WantMsg | ActMsg | PingMsg | QueryMsg | SyncMsg;
