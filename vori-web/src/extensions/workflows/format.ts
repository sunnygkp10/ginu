/**
 * Small, pure formatters for the Workflows list (`workflowlist`, task 68) —
 * kept out of `WorkflowsList.tsx` the same way `triggers/format.ts` is kept
 * out of `TriggersList.tsx`, so the sort rule and the live strip's wording
 * are each written once and unit-testable without rendering.
 */
import { sourceSummary, type TriggerSource } from '../triggers/format';
import type { WorkflowRunActivity, WorkflowRunStatus, WorkflowExtensionRow } from './types';

/** "started by voice" is the honest fallback for `trigger: null` (design
 *  §3.5.4: "it can start three ways: you ask, a trigger fires, or another
 *  workflow calls it" — a `subflow` call isn't this row's business, and a
 *  declared trigger reuses Triggers' own one-line summary rather than a
 *  second copy of it). */
export function triggerSummary(trigger: TriggerSource | null | undefined): string {
  if (!trigger || !trigger.kind) return 'started by voice';
  return sourceSummary(trigger);
}

const STATUS_LABEL: Record<string, string> = {
  running: 'running',
  waiting: 'waiting',
  checkpoint: 'waiting on you',
  queued: 'queued',
  done: 'done',
  failed: 'failed',
  cancelled: 'cancelled',
};

export function runStatusLabel(status: string): string {
  return STATUS_LABEL[status] ?? status;
}

/** The one status that means "this needs the user" — a checkpoint step,
 *  `settings.checkpoint`'s forever-wait (decision §11–19: "the
 *  'waiting on you' strip is the pressure valve"). A plain `waiting` run
 *  (the `wait` step kind, suspended on a duration/trigger/until) does not
 *  need the user and must never sort or read as if it does — that would oversell
 *  it exactly the way a `waiting` run must never read as `running`. */
export function isWaitingOnHim(status: WorkflowRunStatus): boolean {
  return status === 'checkpoint';
}

/** One live run per slug for sorting/display — when more than one run is
 *  live for the same workflow (a queued concurrency setting), the one that
 *  most needs naming wins: checkpoint over running over a plain wait. */
export function primaryActivity(
  rows: WorkflowRunActivity[],
): WorkflowRunActivity | undefined {
  const rank: Record<string, number> = { checkpoint: 2, running: 1 };
  return [...rows].sort((a, b) => (rank[b.status] ?? 0) - (rank[a.status] ?? 0))[0];
}

export function activityBySlug(rows: WorkflowRunActivity[]): Map<string, WorkflowRunActivity> {
  const grouped = new Map<string, WorkflowRunActivity[]>();
  for (const r of rows) {
    const list = grouped.get(r.workflow) ?? [];
    list.push(r);
    grouped.set(r.workflow, list);
  }
  const out = new Map<string, WorkflowRunActivity>();
  for (const [slug, list] of grouped) {
    const primary = primaryActivity(list);
    if (primary) out.set(slug, primary);
  }
  return out;
}

/** Sort: anything waiting on the user first, then most recently run (task 68's
 *  own spec). "Most recently run" prefers a live run's own timestamp, then
 *  falls back to `last_used_at ?? updated_at` — the exact fallback
 *  `vori/extensions/audit.py:_forgotten_findings` already uses for "not
 *  written by anything yet" fields, so ordering degrades the same way the
 *  audit already tolerates rather than inventing a second convention. */
export function sortWorkflows(
  rows: WorkflowExtensionRow[],
  activity: Map<string, WorkflowRunActivity>,
): WorkflowExtensionRow[] {
  const recencyOf = (row: WorkflowExtensionRow): number => {
    const live = activity.get(row.slug);
    if (live) return live.updated_at || live.started_at || 0;
    const lastUsed = row.last_used_at;
    if (typeof lastUsed === 'number' && lastUsed > 0) return lastUsed;
    return row.updated_at || 0;
  };
  return [...rows].sort((a, b) => {
    const aWaiting = isWaitingOnHim(activity.get(a.slug)?.status ?? '') ? 1 : 0;
    const bWaiting = isWaitingOnHim(activity.get(b.slug)?.status ?? '') ? 1 : 0;
    if (aWaiting !== bWaiting) return bWaiting - aWaiting;
    return recencyOf(b) - recencyOf(a);
  });
}

/** The live strip's own text, present only when there is something live to
 *  say — "2 running · 1 waiting on you". Never counts a `waiting` (plain
 *  wait-step) run as `running`; that dishonesty is the reason this strip
 *  exists as its own function instead of a length check inline. */
export function liveStripText(activity: WorkflowRunActivity[]): string | null {
  if (activity.length === 0) return null;
  const running = activity.filter((a) => a.status === 'running').length;
  const waitingOnHim = activity.filter((a) => isWaitingOnHim(a.status)).length;
  const parts: string[] = [];
  const side = activity.reduce((n, a) => Math.max(n, sideBySide(a)), 0);
  if (running > 0) parts.push(`${running} running`);
  if (side > 1) parts.push(`${side} side by side`);
  if (waitingOnHim > 0) parts.push(`${waitingOnHim} waiting on you`);
  return parts.length > 0 ? parts.join(' · ') : null;
}

/** How many branches are in flight at once on a live run: 0 or 1 is the
 *  plain single cursor. */
export function sideBySide(run: WorkflowRunActivity | undefined): number {
  return run?.steps?.length ?? 0;
}

/** What one step is doing in a live run, for the canvas. */
export type StepRunState = 'done' | 'failed' | 'running' | 'waiting' | 'waiting-on-you' | 'waiting-lock';

export interface StepRun {
  state: StepRunState;
  /** The spawned task's label, when this step started one. */
  task?: string;
}

const STEP_STATE_LABEL: Record<StepRunState, string> = {
  done: 'done', failed: 'failed', running: 'running now',
  waiting: 'waiting', 'waiting-on-you': 'waiting on you', 'waiting-lock': 'waiting',
};

export function stepStateLabel(state: StepRunState): string {
  return STEP_STATE_LABEL[state];
}

/** step id -> state, from one live run row. A finished step reads its LAST
 *  outcome (a loop body repeats); the cursor step reads the run's own
 *  status. Tolerates an older backend that sends neither list. */
export function stepRunStates(run: WorkflowRunActivity | undefined): Map<string, StepRun> {
  const out = new Map<string, StepRun>();
  if (!run) return out;
  const tasks = run.task_labels ?? {};
  for (const h of run.history ?? []) {
    out.set(h.step, { state: h.status === 'ok' ? 'done' : 'failed', task: tasks[h.step] });
  }
  const cursors = run.steps?.length ? run.steps : run.step ? [{ step: run.step, branch: '' }] : [];
  for (const c of cursors) {
    if (!c.step) continue;
    const held = c.branch && run.fans
      && Object.values(run.fans).some((f) => f.branches?.[c.branch] === 'waiting-lock');
    const state: StepRunState = held ? 'waiting-lock'
      : run.status === 'checkpoint' ? 'waiting-on-you'
      : run.status === 'waiting' || run.status === 'queued' ? 'waiting' : 'running';
    out.set(c.step, { state, task: tasks[c.step] });
  }
  return out;
}

/** The route that opens a workflow's task: workflow lanes are hidden on the
 *  board by default, so the link turns that filter on. */
export function taskHref(label: string): string {
  return `/tasks?task=${encodeURIComponent(label)}&workflow=1`;
}

/** Why the Run button is disabled, as plain text beside it — or null when it
 *  may be pressed (plan §4.3). Order is the order a person would fix them in:
 *  switch it on, repair it, then wait for the run in the way. A paused run
 *  counts as running here, as it does for `on_busy` on the server. */
export function runBlockReason(opts: {
  enabled: boolean; problemSteps: number; live: boolean; onBusy?: string;
}): string | null {
  if (!opts.enabled) return 'Switched off';
  if (opts.problemSteps > 0) {
    return `Has problems: fix the ${opts.problemSteps === 1 ? '1 marked step' : `${opts.problemSteps} marked steps`}`;
  }
  if (opts.live && (opts.onBusy ?? 'skip') === 'skip') return 'Already running';
  return null;
}

/** The inputs the Run dialog must ask for: required, with no default. */
export function requiredInputs<T extends { name?: string; required?: boolean; default?: unknown }>(
  inputs: T[] | undefined,
): T[] {
  return (inputs ?? []).filter((i) => i.name && i.required
    && (i.default === undefined || i.default === null || i.default === ''));
}
