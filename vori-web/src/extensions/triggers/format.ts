/**
 * Small, pure formatters shared between the Triggers list row and its
 * detail modal (task 40 `triggerui`) — kept out of both components so
 * the "in 4m" / "on any task finishing" wording is written once.
 */
import type { ExtensionRow } from 'vori-types';

export interface TriggerSource {
  kind: 'schedule' | 'at' | 'startup' | 'task_finished' | 'file_change' | 'hook' | string;
  interval_s?: number;
  catch_up?: boolean;
  /** at only — an ISO-8601 time with its UTC offset; fires once */
  at?: string;
  /** at only — how late it may still fire (default 900s) */
  grace_s?: number;
  target?: string;
  poll_s?: number;
  states?: string[];
  label?: string;
  role?: string;
  project?: string;
  /** hook only (task 46 `hookui`) — one of `vori/hooks.py`'s `EVENTS` */
  event?: string;
  timeout_s?: number;
}

export interface TriggerCondition {
  kind: 'script' | 'integration' | 'agent' | string;
  run?: string;
  integration?: string;
  agent?: string;
}

export interface TriggerAction {
  kind: 'task' | 'workflow' | 'call' | string;
  agent?: string;
  brief?: string;
  verb?: string;
  act_now?: boolean;
}

export interface TriggerExtensionRow extends ExtensionRow {
  trigger_source: TriggerSource;
  condition: TriggerCondition | null;
  action: TriggerAction;
  mode: string;
  /** hook only (task 46) — `vori/extensions/triggers.py`'s `_facade_row`
   *  carries these two through; meaningless, and defaulted harmlessly, on
   *  the four watch sources. */
  on_hang: 'allow' | 'block' | string;
  may_change: boolean;
}

/** `ext_activity.triggers[i]` (design §2.9) — never merged into the
 *  definition row (`vori/extensions/triggers.py`'s own `_row()` docstring),
 *  read from `useExtActivity` instead and joined here by slug. */
export interface TriggerActivity {
  slug: string;
  status: string;
  next_due_at: number;
  last_fired_at: number;
  last_outcome: string;
  last_error: string;
  consecutive_errors: number;
  current_interval_s: number;
  /** `at` only — how the one-shot ended (`filed`, `missed`, …); empty
   *  until it has. Optional so an older backend reads as "not yet". */
  spent_outcome?: string;
  spent_at?: number;
  spent_detail?: string;
}

/** An `at` time as the reader's own clock shows it: "15:00 today",
 *  "09:30, 14 Oct". Falls back to the raw string when it doesn't parse. */
export function fmtAt(at: string | undefined, now: Date = new Date()): string {
  if (!at) return '—';
  const d = new Date(at);
  if (Number.isNaN(d.getTime())) return at;
  const hm = d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
  if (d.toDateString() === now.toDateString()) return `${hm} today`;
  const day = d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
  return d.getFullYear() === now.getFullYear() ? `${hm}, ${day}` : `${hm}, ${day} ${d.getFullYear()}`;
}

function fmtDuration(s: number): string {
  const n = Math.round(s);
  if (n < 60) return `${n}s`;
  if (n < 3600) return `${Math.round(n / 60)}m`;
  if (n < 86400) return `${Math.round(n / 3600)}h`;
  return `${Math.round(n / 86400)}d`;
}

/** The row's own "in 4m" / "on any task finishing" cell. `activity` is
 *  `undefined` when nothing has ever reported this trigger's runtime state
 *  (no session has wired the engine's activity contribution yet, or it
 *  simply hasn't ticked) — the honest fallback names the source instead of
 *  guessing a countdown. */
export function whenNext(source: TriggerSource | undefined | null, activity?: TriggerActivity): string {
  if (!source || !source.kind) return '—';
  if (source.kind === 'schedule') {
    if (activity?.next_due_at) {
      const deltaS = activity.next_due_at - Date.now() / 1000;
      return deltaS <= 0 ? 'due now' : `in ${fmtDuration(deltaS)}`;
    }
    return source.interval_s ? `every ${fmtDuration(source.interval_s)}` : 'on a schedule';
  }
  if (source.kind === 'at') {
    if (activity?.spent_outcome === 'missed') return `missed ${fmtAt(source.at)}`;
    if (activity?.spent_outcome) return `fired ${fmtAt(source.at)}`;
    if (activity?.next_due_at) {
      const deltaS = activity.next_due_at - Date.now() / 1000;
      if (deltaS <= 0) return 'due now';
      if (deltaS < 86400) return `in ${fmtDuration(deltaS)}`;
    }
    return `once at ${fmtAt(source.at)}`;
  }
  if (source.kind === 'task_finished') {
    const parts: string[] = [];
    if (source.role) parts.push(`a ${source.role} task`);
    if (source.label) parts.push(`matching \`${source.label}\``);
    if (source.project) parts.push(`in ${source.project}`);
    const states = source.states && source.states.length > 0 ? source.states : ['finished'];
    const stateWord = states.length === 1 && states[0] === 'finished' ? 'finishing' : `ending ${states.join('/')}`;
    return parts.length > 0 ? `on ${parts.join(' ')} ${stateWord}` : `on any task ${stateWord}`;
  }
  if (source.kind === 'file_change') {
    return source.target ? `watching \`${source.target}\`` : 'watching a file';
  }
  if (source.kind === 'startup') return 'on session start';
  return '—';
}

/** The one state a trigger row shows, in words: "Paused", "Runs in 10h",
 *  "Runs at session start". Exactly one phrase per row — a paused trigger
 *  never also reads "due now". `tone` lets the row colour only the failing
 *  case. */
export function triggerState(
  source: TriggerSource | undefined | null,
  opts: { enabled: boolean; mode?: string },
  activity?: TriggerActivity,
): { text: string; tone: 'normal' | 'error' } {
  if (activity?.spent_outcome) {
    return { text: activity.spent_outcome === 'missed' ? 'Missed' : 'Fired once', tone: 'normal' };
  }
  if (!opts.enabled) return { text: 'Paused', tone: 'normal' };
  if ((activity?.consecutive_errors ?? 0) > 0) return { text: 'Failing, retrying', tone: 'error' };
  if (!source || !source.kind) return { text: 'Runs on its own', tone: 'normal' };
  const now = Date.now() / 1000;
  const untilDue = activity?.next_due_at ? activity.next_due_at - now : null;
  if (source.kind === 'schedule') {
    if (untilDue !== null) return { text: untilDue <= 0 ? 'Runs now' : `Runs in ${fmtDuration(untilDue)}`, tone: 'normal' };
    return { text: source.interval_s ? `Runs every ${fmtDuration(source.interval_s)}` : 'Runs on a schedule', tone: 'normal' };
  }
  if (source.kind === 'at') {
    if (untilDue !== null && untilDue <= 0) return { text: 'Runs now', tone: 'normal' };
    if (untilDue !== null && untilDue < 86400) return { text: `Runs in ${fmtDuration(untilDue)}`, tone: 'normal' };
    return { text: `Runs at ${fmtAt(source.at)}`, tone: 'normal' };
  }
  if (source.kind === 'startup') return { text: 'Runs at session start', tone: 'normal' };
  if (source.kind === 'task_finished') {
    const w = whenNext(source);
    return { text: `Runs ${w}`, tone: 'normal' };
  }
  if (source.kind === 'file_change') {
    return { text: source.target ? `Runs when ${source.target} changes` : 'Runs when a file changes', tone: 'normal' };
  }
  if (source.kind === 'hook' || opts.mode === 'hook') {
    return { text: source.event ? `Runs on ${source.event}` : 'Runs inside another action', tone: 'normal' };
  }
  return { text: 'Runs on its own', tone: 'normal' };
}

/** The back-off tooltip: what "in Xm" actually means once a streak has
 *  doubled the interval (TR-12). `undefined` when there's nothing to
 *  explain — a healthy trigger's own `interval_s` already says it plainly
 *  in the row. */
export function backoffNote(source: TriggerSource | undefined | null, activity?: TriggerActivity): string | undefined {
  if (!activity || activity.consecutive_errors <= 0) return undefined;
  const base = source?.kind === 'schedule' ? source.interval_s : undefined;
  const current = activity.current_interval_s;
  if (!current) {
    return `${activity.consecutive_errors} check${activity.consecutive_errors === 1 ? '' : 's'} in a row failed — backing off`;
  }
  const baseNote = base ? ` (was every ${fmtDuration(base)})` : '';
  return `${activity.consecutive_errors} check${activity.consecutive_errors === 1 ? '' : 's'} in a row failed — ` +
    `backed off to every ${fmtDuration(current)}${baseNote}, doubling on each further failure up to an hour`;
}

/** The "when" section's one-line summary of the source + its config —
 *  the detail modal's plain-English restatement of `trigger_source`. */
export function sourceSummary(source: TriggerSource | undefined | null): string {
  if (!source || !source.kind) return '—';
  if (source.kind === 'schedule') {
    const catchUp = source.catch_up ? ', catching up once at startup if it was missed' : '';
    return `every ${fmtDuration(source.interval_s ?? 0)}${catchUp}`;
  }
  if (source.kind === 'at') {
    const late = source.catch_up
      ? 'fires however late if Ginu was off'
      : `fires up to ${fmtDuration(source.grace_s ?? 900)} late if Ginu was off, otherwise marked missed`;
    return `once, at ${fmtAt(source.at)} — ${late}`;
  }
  if (source.kind === 'file_change') {
    return `watches \`${source.target ?? '—'}\`, checked every ${fmtDuration(source.poll_s ?? 300)}`;
  }
  if (source.kind === 'task_finished') return whenNext(source);
  if (source.kind === 'startup') return 'fires once, the first time Ginu starts after being created';
  return '—';
}

/** TR-9's mechanical rule, restated client-side for display only — the
 *  authoritative, dismiss-tracking check is
 *  `vori/extensions/trigger_condition.py:should_warn_cost`, which reads
 *  live `~/.vori/triggers.json` state this screen has no query for yet.
 *  This mirrors the same threshold (`CFG.TRIGGER_AGENT_WARN_S`, 900s) so
 *  the modal can say the same thing in advance, not so it can enforce it. */
const AGENT_CONDITION_WARN_S = 900;

/** The hook detail's "verdict" line — what a hook may answer, and what
 *  happens when it doesn't answer in time. Display only; the authoritative
 *  gates are the four in `vori/extensions/hooks.py`'s module docstring and
 *  `vori/hooks.py`'s waiter (HK-6 and the hang design). */
export function verdictSummary(onHang: string, mayChange: boolean): string {
  const hang = onHang === 'block'
    ? 'blocks the action on timeout'
    : 'allows the action on timeout';
  const change = mayChange
    ? 'may rewrite the call before it runs — diffed into every run, said aloud each time'
    : 'may only allow or block — never rewrites the call';
  return `${hang} · ${change}`;
}

export function costWarning(source: TriggerSource | undefined | null, condition: TriggerCondition | null | undefined): string | undefined {
  if (!source || !condition || condition.kind !== 'agent') return undefined;
  const intervalS = source.kind === 'schedule' ? source.interval_s ?? 0 : 0;
  if (source.kind !== 'schedule' || intervalS >= AGENT_CONDITION_WARN_S) return undefined;
  return `an agent condition checked every ${fmtDuration(intervalS)} spawns a worker that often — ` +
    'Ginu can write a free script to do the same check instead, say the word';
}

/** A read-only YAML-shaped preview of the envelope for "view raw" — not a
 *  real YAML dumper (no anchors, no quoting edge cases), just enough to
 *  read like the file on disk. The actual edit surface is Monaco on the
 *  real bytes, opened by `trigger_raw_edit`; this is display only. */
export function toYamlish(value: unknown, indent = 0): string {
  const pad = '  '.repeat(indent);
  if (value === null || value === undefined) return 'null';
  if (typeof value !== 'object') return String(value);
  if (Array.isArray(value)) {
    if (value.length === 0) return '[]';
    return value.map((v) =>
      typeof v === 'object' && v !== null
        ? `${pad}- ${toYamlish(v, indent + 1).trimStart()}`
        : `${pad}- ${toYamlish(v)}`,
    ).join('\n');
  }
  const entries = Object.entries(value as Record<string, unknown>);
  if (entries.length === 0) return '{}';
  return entries.map(([k, v]) => {
    if (v !== null && typeof v === 'object' && (Array.isArray(v) ? v.length > 0 : Object.keys(v).length > 0)) {
      return `${pad}${k}:\n${toYamlish(v, indent + 1)}`;
    }
    return `${pad}${k}: ${toYamlish(v)}`;
  }).join('\n');
}
