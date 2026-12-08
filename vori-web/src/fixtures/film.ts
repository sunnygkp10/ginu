/**
 * Example data for the launch film's screen captures.
 *
 * ONE believable project runs through every state: an engineer on a small
 * team building an evaluation suite for an AI customer-support agent. The
 * tasks, the notes, the conversation and the sessions all talk about that
 * project, so any two frames cut together read as the same person's day.
 *
 * Everything here is invented: no real names, companies, hosts or paths.
 * Times are built from "now" so the app's own "3d ago" / "today" wording
 * stays true on whatever day a capture is taken.
 */

import type { ConnState } from '../store/live';
import { QueryError } from '../connection/connection';

export interface FilmFixture {
  slices: Record<string, unknown>;
  acts?: string[];
  conn?: ConnState;
  /** answers for server queries (Memory reads its notes this way, not from a slice) */
  queries?: Record<string, (params: Record<string, unknown>) => unknown>;
  /** open the attention panel once the state is installed */
  openAttention?: boolean;
}

const MIN = 60;
const HOUR = 3600;
const DAY = 86400;

const nowS = () => Date.now() / 1000;
const ago = (seconds: number) => nowS() - seconds;
const iso = (secondsAgo: number) =>
  new Date(Date.now() - secondsAgo * 1000).toISOString().replace(/\.\d{3}Z$/, 'Z');
const isoDate = (days: number) => iso(days * DAY);

// ---------------------------------------------------------------- session

export const FILM_ACTS = [
  'say', 'mic_mute', 'speaker_mute', 'approve', 'deny', 'always', 'permission_dismiss',
  'permission_reopen', 'navigate_report', 'agent_send', 'archived_list', 'task_delete',
  'task_done', 'task_run', 'task_seen', 'session_command',
];

export function filmSession(over: Record<string, unknown> = {}) {
  return {
    mode: 'normal', mic_attention: 'voice', incognito: false,
    activity: 'listening', activity_detail: '', transport: 'local',
    remote: { state: 'off', capability: '', remaining_s: 0 },
    started_at: nowS() - 2 * HOUR, duration_s: 2 * HOUR,
    model: 'claude-opus-5', permission_mode: 'default',
    cpu_pct: 0, mem_pct: 0, speaker_muted: false, mic_muted: false,
    ...over,
  };
}

// ---------------------------------------------------------------- tasks

const PROJECT_SLUG = 'support-eval';
const PROJECT_NAME = 'Support agent eval suite';

type Rec = Record<string, unknown>;

function rec(label: string, over: Rec): Rec {
  return {
    label, title: label, status: 'queued', executor: 'analyst', role: 'analyst',
    platform: 'claude', task: '', result: '', summary: '', tail: [], session_id: '',
    schema_version: 1, pid: 0, base_branch: 'main', base_commit: '4f2a9c1',
    branch: '', head_commit: '', dirty_files: 0, commits: 0, harvest_note: '',
    transcript_path: '', worktree_path: '', spawned_at: 0, updated_at: 0,
    blocked_since: 0, question: '', dependents: 0, irreversible_pending: false,
    tool_uses: 0, model: 'sonnet', narrate: false, project_slug: '', ...over,
  };
}

const T_SCORE = 'score-last-nights-traces';
const T_REFUND = 'refund-regression-cases';
const T_REPORT = 'weekly-eval-report';
const T_JUDGES = 'compare-judge-prompts';
const T_ESCALATION = 'escalation-scorer-drop';

const running = {
  score: () => rec(T_SCORE, {
    title: "Score last night's 400 support traces", status: 'running', outcome: 'running',
    executor: 'analyst', role: 'analyst', platform: 'codex', project_slug: PROJECT_SLUG,
    spawned_at: ago(14 * MIN), updated_at: ago(40), tool_uses: 23,
    task: 'Run the judge over the 400 traces sampled last night and write the scores next to the raw files.',
    tail: ['⟩ Bash  python -m evals.score --batch nightly', 'scored 268 / 400'],
  }),
  refund: () => rec(T_REFUND, {
    title: 'Add regression cases for the refund flow', status: 'running', outcome: 'running',
    executor: 'specialist', role: 'specialist', platform: 'claude', project_slug: PROJECT_SLUG,
    spawned_at: ago(31 * MIN), updated_at: ago(20), tool_uses: 41, dirty_files: 3,
    task: 'Turn the six refund tickets from this month into regression cases, each named after the bug it caught.',
    tail: ['⟩ Edit  cases/refund/double_credit_after_partial_return.yaml'],
    worktree_path: `worktrees/${T_REFUND}`, branch: `task/${T_REFUND}`,
  }),
  judges: () => rec(T_JUDGES, {
    title: 'Compare the two judge prompts', status: 'running', outcome: 'running',
    executor: 'reviewer', role: 'reviewer', platform: 'claude', project_slug: PROJECT_SLUG,
    spawned_at: ago(9 * MIN), updated_at: ago(15), tool_uses: 12,
    task: 'Run prompt A and prompt B over the same 120 labelled cases and report where they disagree.',
  }),
};

const blockedReport = () => rec(T_REPORT, {
  title: 'Draft the weekly eval report', status: 'blocked', outcome: 'blocked',
  executor: 'specialist', role: 'specialist', platform: 'claude', project_slug: PROJECT_SLUG,
  spawned_at: ago(52 * MIN), updated_at: ago(6 * MIN), blocked_since: ago(6 * MIN),
  question: 'Raise the refund threshold to 0.82?', needs_you: true, tool_uses: 29,
  task: 'Write this week’s eval report from the nightly scores.',
});

const finishedScore = (unseenCard: boolean) => rec(T_SCORE, {
  title: "Score last night's 400 support traces", status: 'finished', outcome: 'merged_main',
  delivery: 'merged', delivery_branch: 'main', delivery_note: 'scores are committed on main',
  executor: 'analyst', role: 'analyst', platform: 'codex', project_slug: PROJECT_SLUG,
  spawned_at: ago(3 * HOUR), updated_at: ago(2 * HOUR), terminal_at: ago(2 * HOUR),
  done_at: ago(2 * HOUR), seen_at: unseenCard ? 0 : ago(HOUR), tool_uses: 58, commits: 1,
  result: 'Scored 400 traces. Refund scorer averages 0.81. Escalation scorer averages 0.74, down from 0.83 last week.',
  summary: 'Scored 400 traces. The escalation scorer is down nine points.',
});

const finishedJudges = (unseenCard: boolean) => rec(T_JUDGES, {
  title: 'Compare the two judge prompts', status: 'finished', outcome: 'awaiting_review',
  delivery: 'unmerged', executor: 'reviewer', role: 'reviewer', platform: 'claude',
  project_slug: PROJECT_SLUG, spawned_at: ago(5 * HOUR), updated_at: ago(4 * HOUR),
  terminal_at: ago(4 * HOUR), seen_at: unseenCard ? 0 : ago(3 * HOUR), tool_uses: 44, commits: 2,
  worktree_path: `worktrees/${T_JUDGES}`, branch: `task/${T_JUDGES}`,
  result: 'Prompt B agrees with the human labels on 91% of cases, prompt A on 84%. They disagree mostly on partial refunds.',
  summary: 'Prompt B is closer to the human labels.',
});

const queuedNext = () => rec(T_JUDGES, {
  title: 'Compare the two judge prompts', status: 'queued', outcome: 'queued',
  executor: 'reviewer', role: 'reviewer', project_slug: '', queued_at: ago(3 * HOUR),
  due: dueIn(2), priority: 'normal',
});

const queuedEscalation = () => rec(T_ESCALATION, {
  title: 'Find why the escalation scorer dropped', status: 'queued', outcome: 'queued',
  executor: 'analyst', role: 'analyst', project_slug: '', queued_at: ago(20),
  due: dueIn(0), priority: 'high',
});

function dueIn(days: number): string {
  const d = new Date(Date.now() + days * DAY * 1000);
  const p = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

function projectsSlice() {
  return {
    products: [], active: PROJECT_SLUG,
    projects: [{
      slug: PROJECT_SLUG, name: PROJECT_NAME, product: '', status: 'active',
      problem: 'Know, every morning, whether the support agent got better or worse.',
      summary: 'Nightly scoring, regression cases and a weekly report for the support agent.',
      stage: 'build', stage_label: 'Build', stages: {},
      tasks: { open: 0, done: 0, board_open: 0, rows: [] },
      learned: {}, updated_at: ago(MIN),
    }],
  };
}

function agentsSlice(records: Rec[]) {
  return { agents: Object.fromEntries(records.map((r) => [r.label as string, r])), scratchpad: {} };
}

/** C3 — Tasks board, agents running side by side, one queued card behind them */
export function tasksRunning(): FilmFixture {
  return {
    slices: {
      session: filmSession(),
      projects: projectsSlice(),
      agents: agentsSlice([running.score(), running.refund(), blockedReport(), queuedNext()]),
    },
    acts: FILM_ACTS,
  };
}

/** C4 — the Done lane: two finished cards, one not yet opened */
export function tasksDone(): FilmFixture {
  return {
    slices: {
      session: filmSession(),
      projects: projectsSlice(),
      agents: agentsSlice([
        running.refund(), finishedScore(true), finishedJudges(false), queuedEscalation(),
      ]),
    },
    acts: FILM_ACTS,
  };
}

/** C5 — the bell open with exactly one waiting decision, nothing resolved */
export function attentionWaiting(): FilmFixture {
  return {
    slices: {
      session: filmSession(),
      projects: projectsSlice(),
      agents: agentsSlice([running.score(), running.refund(), blockedReport()]),
    },
    acts: FILM_ACTS,
    openAttention: true,
  };
}

/** C9 (queue frame) — the card Ginu just filed lands at the top of Next up */
export function tasksNewCard(): FilmFixture {
  return {
    slices: {
      session: filmSession(),
      projects: projectsSlice(),
      agents: agentsSlice([
        running.score(), running.refund(), blockedReport(), queuedEscalation(), queuedNext(),
      ]),
    },
    acts: FILM_ACTS,
  };
}

// ---------------------------------------------------------------- home / voice

const Q1 = "Ginu, what's running right now?";
const A1 = "Two tasks. Scoring last night's traces, and the refund regression cases. The weekly rep";
const Q2 = 'Wait, check the escalation scorer first.';
const A2 = 'Of course. Starting there.';

const baseConversation = {
  pending: [], speaking: {}, partial: '',
  turn_active: false, turn_tools: [], turn_count: 6,
};

/** word-level cues for `useKaraokeChars`: [seconds-from-start, char-offset-at-word-end] */
function cuesFor(text: string, secondsPerWord = 0.34): Array<[number, number]> {
  const cues: Array<[number, number]> = [];
  let at = 0;
  for (const word of text.split(/(\s+)/)) {
    if (word.trim()) cues.push([cues.length * secondsPerWord, at + word.length]);
    at += word.length;
  }
  return cues;
}

export type FilmVoice = 'thinking' | 'speaking' | 'listening' | 'speaking-again';

/** The words and the cue clock a speaking state is driven by. */
export const SPEAKING_TEXT: Record<'speaking' | 'speaking-again', string> = {
  speaking: A1,
  'speaking-again': A2,
};

export function homeVoice(kind: FilmVoice, over: Record<string, unknown> = {}): FilmFixture {
  const you1 = { kind: 'you', text: Q1 };
  switch (kind) {
    case 'thinking': // C6 — the user's words are on the line, the face is thinking
      return {
        slices: {
          session: filmSession({ activity: 'thinking', ...over }),
          conversation: { ...baseConversation, lines: [you1], turn_active: true, turn_count: 1 },
        },
        acts: FILM_ACTS,
      };
    case 'speaking': // C7 — the reply, lit word by word off the cue clock
      return {
        slices: {
          session: filmSession({ activity: 'speaking', ...over }),
          conversation: {
            ...baseConversation, lines: [you1], turn_count: 1,
            speaking: { text: A1, spoken_chars: 0, cues: cuesFor(A1) },
          },
        },
        acts: FILM_ACTS,
      };
    case 'listening': // C8 — Ginu was cut off; the user's next words fill the prompt line
      return {
        slices: {
          session: filmSession({ activity: 'hearing', ...over }),
          conversation: {
            ...baseConversation, turn_count: 1,
            lines: [you1, { kind: 'claude', text: A1 }],
            partial: Q2,
          },
        },
        acts: FILM_ACTS,
      };
    case 'speaking-again': // C9 (home frame)
      return {
        slices: {
          session: filmSession({ activity: 'speaking', ...over }),
          conversation: {
            ...baseConversation, turn_count: 2,
            lines: [you1, { kind: 'claude', text: A1 }, { kind: 'you', text: Q2 }],
            speaking: { text: A2, spoken_chars: 0, cues: cuesFor(A2) },
          },
        },
        acts: FILM_ACTS,
      };
  }
}

/** C12 — the same conversation on the phone, a connected remote session */
export function phoneRemote(): FilmFixture {
  const base = homeVoice('speaking-again', {
    transport: 'remote', remote: { state: 'connected', capability: 'display', remaining_s: 5400 },
  });
  return { ...base, acts: [...FILM_ACTS, 'session_command'] };
}

// ---------------------------------------------------------------- remote pairing

/**
 * Invented, and shaped like the real thing: a token that is 32 URL-safe
 * characters, a six-digit passcode, and a relay on the reserved `.example`
 * TLD (which can never resolve). None of it ever touched a server.
 */
export const FILM_REMOTE = {
  host: 'relay.example',
  token: 'fT3k9XpLq2WvRm8NdYb4HsJc7ZaE1uGo',
  passcode: '528146',
  url: 'https://relay.example/r/fT3k9XpLq2WvRm8NdYb4HsJc7ZaE1uGo',
};

/** C13 — the Mac after "Ginu, open remote": the Home scratchpad's pairing
 *  card (QR + passcode). The QR and passcode ride the live `pairing` stream,
 *  set by installFixtures; the session slice says a window is waiting. */
export function remoteOpen(): FilmFixture {
  return {
    slices: {
      session: filmSession({
        activity: 'listening',
        remote: { state: 'waiting', capability: '', remaining_s: 30 * 60 },
      }),
      conversation: {
        ...baseConversation, turn_count: 1,
        lines: [{ kind: 'you', text: 'Ginu, open remote.' }],
      },
    },
    acts: FILM_ACTS,
  };
}

/** C14 / C15 — the phone before pairing. The pages themselves are the real
 *  PairGate screens; the fixture only gives them an idle session behind. */
export function remotePhone(): FilmFixture {
  return { slices: { session: filmSession() }, acts: [] };
}

// ---------------------------------------------------------------- settings / engine

const claudeModels = [
  { id: 'haiku', label: 'Haiku', tier: 'light', description: 'Fast and cheap', default: true },
  { id: 'sonnet', label: 'Sonnet', tier: 'standard', description: 'Balanced', default: true },
  { id: 'opus', label: 'Opus', tier: 'deep', description: 'Most capable', default: true },
];
const codexModels = [
  { id: 'codex-mini', label: 'Codex mini', tier: 'light', description: 'Fast', default: true },
  { id: 'codex', label: 'Codex', tier: 'standard', description: 'Balanced', default: true },
  { id: 'codex-max', label: 'Codex max', tier: 'deep', description: 'Most capable', default: true },
];

/** C11 — Settings, Engine: Claude and Codex rows, nothing else */
export function settingsEngine(): FilmFixture {
  const row = (alias: string | null) => ({
    alias, pinned: false, source: 'default' as const, default_model: alias,
    effort: null, default_effort: '', model: alias,
  });
  return {
    slices: {
      session: filmSession(),
      settings: {
        voice: 'af_heart', speed: { current: 1, default: 1, min: 0.7, max: 1.4, step: 0.05 },
        tone: 'warm', verbosity: '', diagnostics: false,
        ui: { components: false, panels: true }, keyboard: [],
        model: 'opus', worker_model: 'sonnet',
        adaptive: { eagerness: 0, pause_floor_ms: 0, pause_floor_prior_ms: 0 },
        worker_cap: { current: 4, default: 4, min: 1, max: 20 },
        provenance: {},
        scratchpad: {
          autoclose: false, idle_floor_s: 60, idle_per_chars: 400, idle_per_chars_s: 1,
          idle_ceiling_s: 120, countdown_s: 15,
        },
        appearance: { theme: 'porcelain' },
        engine: {
          platform: 'claude', platforms: ['claude', 'codex'],
          availability: [
            { id: 'claude', label: 'Claude Code', installed: true, auth: 'authenticated', version: '2.1.4', login: 'claude login' },
            { id: 'codex', label: 'Codex CLI', installed: true, auth: 'authenticated', version: '0.58.0', login: 'codex login' },
          ],
          discovery: { running: false, checked_at: ago(3 * MIN) },
          effort_choices: {},
          rows: {
            conversation: row('opus'), light: row('haiku'),
            standard: row('sonnet'), deep: row('opus'),
          },
          platform_models: {
            claude: { single_model: null, apex: 'fable' },
            codex: { single_model: null, apex: null },
          },
          catalogs: {
            claude: { platform: 'claude', source: 'registry', authoritative: false, at: null, error: null, models: claudeModels },
            codex: { platform: 'codex', source: 'cli', authoritative: true, at: ago(3 * MIN), error: null, models: codexModels },
          },
          cli_version: '2.1.4', mapped_at: ago(2 * HOUR),
          mapping: { state: 'ok', note: null, at: ago(2 * HOUR) },
          worker: {
            override: false, tiers: {}, inherits_from: 'claude',
            resolved: {
              light: { platform: 'claude', fallback: null },
              standard: { platform: 'claude', fallback: null },
              deep: { platform: 'claude', fallback: null },
            },
          },
        },
      },
    },
    acts: [...FILM_ACTS, 'set_engine_row', 'set_engine_platform', 'cli_login'],
  };
}

// ---------------------------------------------------------------- memory

interface Note {
  id: string;
  scope: string;
  kind: 'fact' | 'decision' | 'convention' | 'assumption';
  title: string;
  body: string;
  createdDaysAgo: number;
  confirmedDaysAgo: number | null;
  confirmations: number;
  status?: 'active' | 'superseded';
  supersededBy?: string;
  supersedes?: string;
  history: Array<{ daysAgo: number; actor: string; reason: string }>;
}

const NOTES: Note[] = [
  // ---- about you
  {
    id: 'n-role', scope: 'about-me', kind: 'fact',
    title: 'Works as an ML engineer on a small support-AI team',
    body: 'Builds the evaluation side of a customer-support agent: the scorers, the test cases and the weekly report. The team is four people, and nobody else owns evals.',
    createdDaysAgo: 46, confirmedDaysAgo: 12, confirmations: 3,
    history: [
      { daysAgo: 46, actor: 'you', reason: 'remember' },
      { daysAgo: 12, actor: 'dreamer', reason: 'memory-confirm' },
    ],
  },
  {
    id: 'n-stack', scope: 'about-me', kind: 'fact',
    title: 'Stack: Python, pytest and a judge-model eval harness',
    body: 'Everything is Python. Tests run under pytest. Scoring goes through a judge-model harness: each trace is graded against a rubric and the scores land next to the raw files.',
    createdDaysAgo: 44, confirmedDaysAgo: 5, confirmations: 4,
    history: [
      { daysAgo: 44, actor: 'dreamer', reason: 'memory-extract' },
      { daysAgo: 5, actor: 'dreamer', reason: 'memory-confirm' },
    ],
  },
  {
    id: 'n-report', scope: 'about-me', kind: 'fact',
    title: 'Wants a written report before any score change merges',
    body: 'A change that moves a score gets a short written report first: what moved, by how much, and why. The code can wait for it. A number changing with no explanation is the thing to avoid.',
    createdDaysAgo: 31, confirmedDaysAgo: 2, confirmations: 3,
    history: [
      { daysAgo: 31, actor: 'you', reason: 'remember' },
      { daysAgo: 2, actor: 'dreamer', reason: 'memory-confirm' },
    ],
  },
  // ---- conventions
  {
    id: 'n-case-names', scope: 'conventions', kind: 'convention',
    title: 'Eval cases are named after the bug they caught',
    body: 'A regression case is named for the failure, not the feature: double_credit_after_partial_return, not refund_test_14. Anyone reading the case list can see what has gone wrong before.',
    createdDaysAgo: 38, confirmedDaysAgo: 3, confirmations: 5,
    history: [
      { daysAgo: 38, actor: 'dreamer', reason: 'memory-extract' },
      { daysAgo: 3, actor: 'dreamer', reason: 'memory-confirm' },
    ],
  },
  {
    id: 'n-scorer-threshold', scope: 'conventions', kind: 'convention',
    title: 'Never change a scorer and its threshold in the same commit',
    body: 'If a scorer and its pass mark move together, nobody can tell which one changed the result. One commit changes the scorer, a later one changes the threshold, each with its own report.',
    createdDaysAgo: 29, confirmedDaysAgo: 1, confirmations: 4,
    history: [
      { daysAgo: 29, actor: 'you', reason: 'remember' },
      { daysAgo: 1, actor: 'dreamer', reason: 'memory-confirm' },
    ],
  },
  {
    id: 'n-summary', scope: 'conventions', kind: 'convention',
    title: 'Every eval run writes a one-page summary beside its raw scores',
    body: 'The summary lists the run size, the mean for each scorer, the three biggest movers and anything that failed to score. It is plain text and it is short enough to read before coffee.',
    createdDaysAgo: 21, confirmedDaysAgo: 6, confirmations: 2,
    history: [{ daysAgo: 21, actor: 'dreamer', reason: 'memory-extract' }],
  },
  // ---- decisions
  {
    id: 'n-refund-threshold', scope: 'decisions', kind: 'decision',
    title: 'Refund scorer threshold stays at 0.8 until two weeks of clean runs',
    body: 'Decided after the refund scorer passed a run that a person would have failed. The threshold stays at 0.8. It can move to 0.82 once there are two weeks of nightly runs with no false passes, and the change comes with a written report.\n\nReason: raising it sooner would have hidden the double-credit bug that the new regression cases now catch.',
    createdDaysAgo: 17, confirmedDaysAgo: 1, confirmations: 3,
    supersedes: 'n-refund-old',
    history: [
      { daysAgo: 17, actor: 'you', reason: 'remember' },
      { daysAgo: 9, actor: 'dreamer', reason: 'memory-refine' },
      { daysAgo: 1, actor: 'dreamer', reason: 'memory-confirm' },
    ],
  },
  {
    id: 'n-refund-old', scope: 'decisions', kind: 'decision',
    title: 'Refund scorer threshold is 0.75',
    body: 'The first pass mark for the refund scorer, set when the suite was new.',
    createdDaysAgo: 60, confirmedDaysAgo: 17, confirmations: 2,
    status: 'superseded', supersededBy: 'n-refund-threshold',
    history: [{ daysAgo: 60, actor: 'you', reason: 'remember' }],
  },
  {
    id: 'n-judge-versions', scope: 'decisions', kind: 'decision',
    title: 'Judge prompts are versioned, and the old one stays runnable for a month',
    body: 'Each judge prompt gets a version number. A new version replaces the old one for nightly runs, but the old one stays runnable for a month so any score can be reproduced.',
    createdDaysAgo: 24, confirmedDaysAgo: 8, confirmations: 2,
    history: [{ daysAgo: 24, actor: 'you', reason: 'remember' }],
  },
  {
    id: 'n-sampling', scope: 'decisions', kind: 'decision',
    title: 'Nightly sampling is 400 traces, never the same customer twice',
    body: 'Four hundred traces a night is enough to see a move of two points and small enough to score before the team starts. A customer appears at most once per run so one noisy thread cannot dominate.',
    createdDaysAgo: 33, confirmedDaysAgo: 4, confirmations: 3,
    history: [
      { daysAgo: 33, actor: 'you', reason: 'remember' },
      { daysAgo: 4, actor: 'dreamer', reason: 'memory-confirm' },
    ],
  },
  // ---- products
  {
    id: 'n-agent', scope: 'products/support-agent', kind: 'fact',
    title: 'The support agent answers refund, shipping and account questions',
    body: 'The product under test is a customer-support agent. It handles three kinds of question: refunds, shipping and account access. Refund questions are the most common and the most costly to get wrong.',
    createdDaysAgo: 40, confirmedDaysAgo: 10, confirmations: 2,
    history: [{ daysAgo: 40, actor: 'dreamer', reason: 'memory-extract' }],
  },
  // ---- the eval suite project
  {
    id: 'n-suite', scope: 'projects/support-eval', kind: 'fact',
    title: 'The suite has three scorers: refund, escalation and tone',
    body: 'Refund checks that the right amount went to the right place. Escalation checks that the agent hands a conversation to a person when it should. Tone checks that the reply is polite and plain. Each scores from 0 to 1.',
    createdDaysAgo: 36, confirmedDaysAgo: 3, confirmations: 4,
    history: [
      { daysAgo: 36, actor: 'dreamer', reason: 'memory-extract' },
      { daysAgo: 3, actor: 'dreamer', reason: 'memory-confirm' },
    ],
  },
  {
    id: 'n-refund-cases', scope: 'projects/support-eval', kind: 'fact',
    title: 'The refund flow has 31 regression cases, six from real tickets',
    body: 'Twenty-five cases were written by hand. Six came from tickets where the agent really got a refund wrong. Those six are the ones to run first when the refund scorer changes.',
    createdDaysAgo: 9, confirmedDaysAgo: 0, confirmations: 2,
    history: [
      { daysAgo: 9, actor: 'dreamer', reason: 'memory-extract' },
      { daysAgo: 0, actor: 'dreamer', reason: 'memory-confirm' },
    ],
  },
  {
    id: 'n-assumption', scope: 'projects/support-eval', kind: 'assumption',
    title: 'The escalation drop comes from the new refund wording, not the scorer',
    body: 'The escalation scorer fell from 0.83 to 0.74 the night after the refund reply template changed. The timing points at the wording, but nothing has checked it yet. Worth confirming before anyone touches the scorer.',
    createdDaysAgo: 1, confirmedDaysAgo: null, confirmations: 0,
    history: [{ daysAgo: 1, actor: 'dreamer', reason: 'memory-extract' }],
  },
];

function noteEntry(n: Note) {
  return {
    path: `${n.scope}/${n.id}.md`, id: n.id, title: n.title, scope: n.scope,
    status: n.status ?? 'active', note_kind: n.kind, tags: null,
    created: isoDate(n.createdDaysAgo),
    last_confirmed: n.confirmedDaysAgo === null ? '' : isoDate(n.confirmedDaysAgo),
    confirmations: n.confirmations, superseded_by: n.supersededBy ?? null,
    source: null, content_hash: `h-${n.id}`,
  };
}

const isActive = (n: Note) => (n.status ?? 'active') === 'active';
const topicOf = (scope: string) => scope.split('/')[0];
const stamp = (n: Note) => Date.parse(noteEntry(n).last_confirmed || noteEntry(n).created);
const byRecency = (a: Note, b: Note) => stamp(b) - stamp(a) || a.id.localeCompare(b.id);

const TOPICS = ['about-me', 'conventions', 'decisions', 'products', 'projects'];

function noteDetail(id: string) {
  const n = NOTES.find((x) => x.id === id);
  if (!n) return null;
  const e = noteEntry(n);
  return {
    path: e.path,
    frontmatter: {
      id: n.id, title: n.title, scope: n.scope, kind: n.kind, status: n.status ?? 'active',
      created: e.created, last_confirmed: e.last_confirmed, confirmations: n.confirmations,
      ...(n.supersedes ? { supersedes: n.supersedes } : {}),
      ...(n.supersededBy ? { superseded_by: n.supersededBy } : {}),
    },
    body: n.body,
    content_hash: e.content_hash,
    history: [...n.history].sort((a, b) => a.daysAgo - b.daysAgo).map((h, i) => ({
      commit: `${(0x3a91c0 + n.id.length * 977 + i * 4513).toString(16).padStart(8, '0')}`,
      at: iso(h.daysAgo * DAY), actor: h.actor, reason: h.reason,
    })),
    import_peers: 0,
  };
}

const SESSIONS = [
  { hoursAgo: 3, mins: 22, turns: 38, user: 15, text: 'Looked at why the escalation scorer dropped. Agreed to check the refund wording before touching the scorer, and queued the investigation.' },
  { hoursAgo: 27, mins: 41, turns: 64, user: 24, text: 'Added six regression cases for the refund flow from real tickets, each named after the bug it caught. Held the threshold at 0.8.' },
  { hoursAgo: 52, mins: 18, turns: 22, user: 9, text: 'Compared the two judge prompts on 120 labelled cases. Prompt B is closer to the human labels; the disagreement is mostly on partial refunds.' },
  { hoursAgo: 76, mins: 35, turns: 51, user: 19, text: 'Wrote the weekly eval report and agreed it goes out before any score change merges.' },
  { hoursAgo: 124, mins: 12, turns: 17, user: 7, text: 'Set nightly sampling to 400 traces, one per customer.' },
];

const PASSES = [
  { id: 'pass-4', hoursAgo: 2, counts: { learned: 1 }, attention: 1, verdict: 'wants-a-look' as const },
  { id: 'pass-3', hoursAgo: 26, counts: { confirmed: 3 }, attention: 0, verdict: 'routine' as const },
  { id: 'pass-2', hoursAgo: 50, counts: { learned: 2, revised: 1 }, attention: 0, verdict: 'routine' as const },
  { id: 'pass-1', hoursAgo: 74, counts: {}, attention: 0, verdict: 'routine' as const },
];

function memoryQueries(): NonNullable<FilmFixture['queries']> {
  const active = () => NOTES.filter(isActive);
  const passRow = (p: (typeof PASSES)[number]) => ({
    id: p.id, finished: iso(p.hoursAgo * HOUR), verdict: p.verdict, counts: p.counts,
    attention_items: p.attention, status: 'ok',
  });
  return {
    'memory.topics': () => {
      const week = Date.now() - 7 * DAY * 1000;
      const confirmed = active().map(stamp).reduce((a, b) => Math.max(a, b), 0);
      return {
        topics: TOPICS.map((t) => ({ topic: t, count: active().filter((n) => topicOf(n.scope) === t).length })),
        added_this_week: active().filter((n) => Date.parse(isoDate(n.createdDaysAgo)) >= week).length,
        last_confirmed: confirmed ? new Date(confirmed).toISOString() : '',
      };
    },
    'memory.recent': (p) => ({
      entries: active().filter((n) => n.confirmations > 0).sort(byRecency)
        .slice(0, Number(p.limit ?? 20)).map(noteEntry),
    }),
    'memory.tree': (p) => {
      const topic = String(p.topic ?? '');
      const rows = (topic ? active().filter((n) => topicOf(n.scope) === topic) : NOTES).sort(byRecency);
      return { entries: rows.map(noteEntry), has_more: false, cursor: null };
    },
    'memory.note': (p) => {
      const d = noteDetail(String(p.id));
      if (!d) throw new QueryError('not_found', `no note ${String(p.id)}`);
      return d;
    },
    'memory.note.history': (p) => {
      const chain: Note[] = [];
      let cur = NOTES.find((n) => n.id === p.id);
      while (cur?.supersedes) {
        const prev = NOTES.find((n) => n.id === cur!.supersedes);
        if (!prev) break;
        chain.unshift(prev);
        cur = prev;
      }
      const self = NOTES.find((n) => n.id === p.id);
      return { chain: [...chain, ...(self ? [self] : [])].map(noteEntry) };
    },
    'memory.search': (p) => {
      const q = String(p.text ?? '').toLowerCase();
      return { hits: active().filter((n) => `${n.title} ${n.body}`.toLowerCase().includes(q)).map(noteEntry) };
    },
    'memory.sessions': (p) => {
      const n = Number(p.n ?? 20);
      return {
        sessions: SESSIONS.slice(0, n).map((s, i) => ({
          session: `s-${i + 1}`, text: s.text,
          started: iso(s.hoursAgo * HOUR + s.mins * MIN), at: iso(s.hoursAgo * HOUR),
          turns: s.turns, user_turns: s.user, project: PROJECT_NAME, has_handover: false,
        })).map((row, i) => ({ ...row, duration_s: SESSIONS[i].mins * MIN })),
        has_more: SESSIONS.length > n,
      };
    },
    'dreamer.passes': () => ({ passes: PASSES.map(passRow), has_more: false, cursor: null }),
    'dreamer.pass': (p) => {
      const row = PASSES.find((x) => x.id === p.id) ?? PASSES[0];
      return {
        status: 'ok', verdict: row.verdict, finished: iso(row.hoursAgo * HOUR),
        attention_items: row.attention ? ['One assumption is waiting to be confirmed.'] : [],
        changes: [], proposals: [],
      };
    },
  };
}

/** C10 — Memory: topics on the left, notes on the right, all about one project */
export function memoryVault(): FilmFixture {
  const last = PASSES[0];
  return {
    slices: {
      session: filmSession(),
      memory_meta: {
        files: [], incognito: false,
        counts: { 'about-me': 3, conventions: 3, decisions: 3, products: 1, projects: { [PROJECT_SLUG]: 3 } },
        assumptions_unconfirmed: 1, unreconciled: 0,
        embedding: { model: 'local-embedder', status: 'ready', count: NOTES.length },
        last_write: { at: iso(2 * HOUR), actor: 'dreamer', reason: 'memory-extract' },
        dreamer: {
          status: 'idle', current: null,
          scheduled: [{ trigger: 'memory-pass', use_when: 'the conversation has been quiet for half an hour and something new was said', next: '' }],
          recent: [{
            id: last.id, finished: iso(last.hoursAgo * HOUR), verdict: last.verdict,
            counts: last.counts, attention_items: last.attention,
          }],
        },
      },
    },
    acts: [...FILM_ACTS, 'dreamer.run', 'dreamer.cancel', 'memory.forget'],
    queries: memoryQueries(),
  };
}
