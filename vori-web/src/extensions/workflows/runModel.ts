/**
 * The run screens' model (workflow redesign plan §4.1 and §5.1, task X3):
 * the shape of a row from `ext.workflow_runs`, and the pure helpers that
 * turn one into words — state word and colour, a duration, a start time,
 * and the fold that collapses starts that never got going.
 *
 * Times are epoch **seconds** as numbers (the run log's own unit); every
 * conversion to a Date goes through `stampMs`, never `new Date(seconds)`.
 */
import { stampMs } from '../../app/format';

/** Every state a run row can show. `ended` is "no end record and no state
 *  file" — the log stopped without a `run_finished`. Widened so a newer
 *  backend's state renders as itself. */
export type RunState =
  | 'running' | 'pausing' | 'paused' | 'waiting' | 'queued' | 'checkpoint'
  | 'done' | 'failed' | 'needs-human' | 'cancelled' | 'ended' | 'no-record'
  | (string & {});

/** One row of `ext.workflow_runs` (plan §5.1). Every field but the id and
 *  status is optional: an older or partial backend must still draw a row. */
export interface WorkflowRunRow {
  run_id: string;
  status: RunState;
  by?: string | null;
  started_at?: number | null;
  finished_at?: number | null;
  duration_s?: number | null;
  steps_done?: number | null;
  steps_total?: number | null;
  current?: { step: string; title?: string }[];
  reason?: string | null;
  reopened?: number | null;
  /** false when the run ended before any step finished, within 60 s */
  got_going?: boolean | null;
  /** `after_step` while a pause waits for the step in flight */
  pause?: string | null;
}

export const LIVE_STATES: ReadonlySet<string> = new Set([
  'running', 'pausing', 'paused', 'waiting', 'queued', 'checkpoint',
]);

export function isLive(status: string): boolean {
  return LIVE_STATES.has(status);
}

const WORDS: Record<string, string> = {
  running: 'Running',
  pausing: 'Pausing after this step',
  paused: 'Paused',
  waiting: 'Waiting',
  queued: 'Queued',
  checkpoint: 'Waiting on you',
  done: 'Done',
  failed: 'Failed',
  'needs-human': 'Needs you',
  cancelled: 'Stopped',
  ended: 'Ended, no record',
  'no-record': 'Ended, no record',
};

/** The state in the words the screens use (plan §4). */
export function stateWord(status: string): string {
  return WORDS[status] ?? (status ? status[0].toUpperCase() + status.slice(1) : 'Unknown');
}

export type StateTone = 'accent' | 'muted' | 'warning' | 'ok' | 'error';

const TONES: Record<string, StateTone> = {
  running: 'accent',
  pausing: 'muted',
  paused: 'muted',
  waiting: 'muted',
  queued: 'muted',
  checkpoint: 'warning',
  done: 'ok',
  failed: 'error',
  'needs-human': 'warning',
  cancelled: 'muted',
  ended: 'muted',
  'no-record': 'muted',
};

export function stateTone(status: string): StateTone {
  return TONES[status] ?? 'muted';
}

/** The tone as a colour token. The theme has no warning token yet, so the
 *  state hue `--speaking` (the amber) stands in; swapping it later is a
 *  one-line change here. */
export const TONE_COLOR: Record<StateTone, string> = {
  accent: 'var(--accent-text)',
  muted: 'var(--fg-muted)',
  warning: 'var(--speaking)',
  ok: 'var(--ok)',
  error: 'var(--error)',
};

export function stateColor(status: string): string {
  return TONE_COLOR[stateTone(status)];
}

/** A length of time: `48s`, `4m`, `6m 02s`, `1h 17m`, `2h`. Seconds drop
 *  out once it is an hour or more. Empty for anything unreadable. */
export function durationText(seconds?: number | null): string {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0) return '';
  const total = Math.round(seconds);
  if (total < 60) return `${total}s`;
  const m = Math.floor(total / 60);
  const s = total % 60;
  if (total < 3600) return s === 0 ? `${m}m` : `${m}m ${String(s).padStart(2, '0')}s`;
  const h = Math.floor(total / 3600);
  const mm = Math.floor((total % 3600) / 60);
  return mm === 0 ? `${h}h` : `${h}h ${mm}m`;
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/** A start time: relative for the last 24 hours (`just now`, `12m ago`,
 *  `3h ago`), a real date and time beyond that (` `, with the
 *  year when it is not this one). Local time. */
export function startedText(at?: number | string | null, now: number = Date.now()): string {
  const ms = stampMs(at);
  if (ms === null) return '';
  const age = Math.max(0, Math.floor((now - ms) / 1000));
  if (age < 60) return 'just now';
  if (age < 3600) return `${Math.floor(age / 60)}m ago`;
  if (age < 86400) return `${Math.floor(age / 3600)}h ago`;
  const d = new Date(ms);
  const hm = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
  const year = d.getFullYear() === new Date(now).getFullYear() ? '' : ` ${d.getFullYear()}`;
  return `${d.getDate()} ${MONTHS[d.getMonth()]}${year}, ${hm}`;
}

/** Start time plus duration plus who: line 1 of a run card. */
export function runHeadline(run: WorkflowRunRow, now: number = Date.now()): string {
  const parts = [startedText(run.started_at, now)];
  const took = durationText(run.duration_s);
  if (took) parts.push(took);
  if (run.by) parts.push(`started by ${run.by}`);
  return parts.filter(Boolean).join(' · ');
}

// ── folding starts that never got going ──────────────────────────────────

export interface RunEntryOne { kind: 'run'; run: WorkflowRunRow }

/** Consecutive runs that ended before finishing any step, quietly folded.
 *  `reason` is the newest one's that has one; `runs` are newest first. */
export interface RunEntryFolded {
  kind: 'folded';
  runs: WorkflowRunRow[];
  reason: string;
  started_at: number | null;
}

export type RunEntry = RunEntryOne | RunEntryFolded;

export function foldedLabel(entry: RunEntryFolded): string {
  const n = entry.runs.length;
  return `${n} ${n === 1 ? 'start' : 'starts'} that did not get going`;
}

function startOf(run: WorkflowRunRow): number {
  return typeof run.started_at === 'number' ? run.started_at : 0;
}

/**
 * The list's entries: live runs pinned first, then the rest newest first,
 * with each unbroken stretch of did-not-get-going runs folded into one
 * entry. A live run never folds (hiding a live run is worse than showing a
 * noisy one), and an unknown `got_going` never folds.
 */
export function foldRuns(rows: WorkflowRunRow[]): RunEntry[] {
  const live = rows.filter((r) => isLive(r.status))
    .sort((a, b) => startOf(b) - startOf(a));
  const rest = rows.filter((r) => !isLive(r.status))
    .sort((a, b) => startOf(b) - startOf(a));

  const entries: RunEntry[] = live.map((run) => ({ kind: 'run', run }));
  let pending: WorkflowRunRow[] = [];
  const flush = () => {
    if (pending.length === 0) return;
    entries.push({
      kind: 'folded', runs: pending,
      reason: pending.find((r) => r.reason)?.reason ?? '',
      started_at: pending[0].started_at ?? null,
    });
    pending = [];
  };
  for (const run of rest) {
    if (run.got_going === false) pending.push(run);
    else { flush(); entries.push({ kind: 'run', run }); }
  }
  flush();
  return entries;
}

/** The state a row shows: a live run with a pause waiting on the step in
 *  flight reads "Pausing after this step", whatever its status says. */
export function shownState(run: Pick<WorkflowRunRow, 'status' | 'pause'>): RunState {
  return run.pause === 'after_step' && run.status !== 'paused' && isLive(run.status)
    ? 'pausing' : run.status;
}

/** The tone as a theme token name (no `--`), for `StatusDot color`. */
const TONE_TOKEN: Record<StateTone, string> = {
  accent: 'accent', muted: 'fg-muted', warning: 'speaking', ok: 'ok', error: 'error',
};

export function stateToken(status: string): string {
  return TONE_TOKEN[stateTone(status)];
}

/** A run id is `<slug>@<start in epoch ms>`; the start, in seconds, or null. */
export function runIdStart(runId: string): number | null {
  const ms = Number(runId.slice(runId.lastIndexOf('@') + 1));
  return Number.isFinite(ms) && ms > 0 ? ms / 1000 : null;
}

/** A moment as a real date and time, never relative: `14 Nov 23:51`
 *  (with the year when it is not this one). */
export function absoluteText(at?: number | string | null, now: number = Date.now()): string {
  const ms = stampMs(at);
  if (ms === null) return '';
  const d = new Date(ms);
  const hm = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
  const year = d.getFullYear() === new Date(now).getFullYear() ? '' : ` ${d.getFullYear()}`;
  return `${d.getDate()} ${MONTHS[d.getMonth()]}${year} ${hm}`;
}

/** Clock time only: `23:51`. */
export function clockText(at?: number | string | null): string {
  const ms = stampMs(at);
  if (ms === null) return '';
  const d = new Date(ms);
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

/** The route of a run's detail screen. */
export function runHref(slug: string, runId: string): string {
  return `/extensions/workflows/${slug}/runs/${encodeURIComponent(runId)}`;
}
