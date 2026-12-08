/**
 * Pure shaping of `ext.workflow_run`'s `timeline` for the screen (plan
 * §4.2): consecutive steps with the same `phase` grouped under a header
 * that carries the phase's total time (D4), the state a step row reads,
 * and the words for what the engine did after a failure.
 */
import type {
  WorkflowTimelineEvent, WorkflowTimelineFan, WorkflowTimelineRow, WorkflowTimelineStep,
} from 'vori-types';

export type TimelineItem =
  | { kind: 'phase'; phase: string; total_s: number }
  | { kind: 'row'; row: WorkflowTimelineRow; key: string };

/** Flatten rows into phase headers and rows. A step with no phase is listed
 *  flat and ends the group before it; a run-level event stays inside the
 *  group it falls in and never starts or ends one. */
export function groupByPhase(rows: WorkflowTimelineRow[]): TimelineItem[] {
  const out: TimelineItem[] = [];
  let phase = '';
  let header: Extract<TimelineItem, { kind: 'phase' }> | null = null;
  rows.forEach((row, i) => {
    if (row.type === 'step') {
      const p = row.phase || '';
      if (p !== phase) {
        phase = p;
        header = null;
        if (p) {
          header = { kind: 'phase', phase: p, total_s: 0 };
          out.push(header);
        }
      }
      if (header) header.total_s += row.duration_s ?? 0;
    } else if (row.type === 'fan') {
      phase = '';
      header = null;
    }
    out.push({ kind: 'row', row, key: rowKey(row, i) });
  });
  return out;
}

export function rowKey(row: WorkflowTimelineRow, i: number): string {
  if (row.type === 'step') return `step:${row.step}:${row.attempt}:${i}`;
  if (row.type === 'fan') return `fan:${row.step}:${i}`;
  return `event:${row.event}:${i}`;
}

/** The dot colour token for a step attempt's state. */
const STEP_TOKEN: Record<string, string> = {
  ok: 'ok', failed: 'error', running: 'accent', waiting: 'fg-muted',
  'needs-human': 'speaking', interrupted: 'fg-muted', cancelled: 'fg-muted', ended: 'fg-muted',
};

export function stepToken(state: string): string {
  return STEP_TOKEN[state] ?? 'fg-muted';
}

/** A lane's state as a dot token and a word. `waiting-lock` is the lock
 *  (D19) made visible. */
export function laneToken(state: string): string {
  switch (state) {
    case 'done': return 'ok';
    case 'failed': return 'error';
    case 'running': return 'accent';
    case 'needs-human': return 'speaking';
    default: return 'fg-muted';
  }
}

export function laneWord(state: string): string {
  switch (state) {
    case 'done': return 'Done';
    case 'failed': return 'Failed';
    case 'running': return 'Running';
    case 'waiting-lock': return 'Waiting for the merge';
    case 'needs-human': return 'Needs you';
    case 'cancelled': return 'Stopped';
    case 'interrupted': return 'Interrupted';
    default: return state ? state[0].toUpperCase() + state.slice(1) : '';
  }
}

/** A lane's heading: its first step's title, else the branch id. */
export function laneTitle(lane: { branch: string; rows: WorkflowTimelineRow[] }): string {
  const first = lane.rows.find((r): r is WorkflowTimelineStep => r.type === 'step');
  return first?.title || lane.branch;
}

/** The fan block's one-line summary: "3 branches · 2 passed · 1 failed". */
export function fanSummary(fan: WorkflowTimelineFan): string {
  const parts = [`${fan.lanes.length} branches`];
  if (fan.passed.length) parts.push(`${fan.passed.length} passed`);
  if (fan.failed.length) parts.push(`${fan.failed.length} failed`);
  return parts.join(' · ');
}

/** The state as a word, for a step's accessible name and failed rows. */
export function stepStateWord(state: string): string {
  switch (state) {
    case 'ok': return 'Done';
    case 'failed': return 'Failed';
    case 'running': return 'Running';
    case 'waiting': return 'Waiting';
    case 'needs-human': return 'Needs you';
    case 'interrupted': return 'Interrupted';
    case 'cancelled': return 'Stopped';
    case 'ended': return 'Ended, no record';
    default: return state ? state[0].toUpperCase() + state.slice(1) : '';
  }
}

/** What the engine did after a failure, in a sentence. */
export function nextActionText(action: string): string {
  const a = action.trim();
  if (!a) return '';
  const l = a.toLowerCase();
  if (l === 'retry') return 'Retried';
  if (l === 'stop' || l === 'fail' || l === 'halt') return 'Stopped the run';
  if (l === 'continue' || l === 'skip' || l === 'go_on') return 'Went on';
  if (l.startsWith('step:')) return `Went on to ${a.slice(5).trim()}`;
  return a[0].toUpperCase() + a.slice(1);
}

/** The step's kind and agent as one quiet line: `agent · standard`. */
export function kindLine(step: Pick<WorkflowTimelineStep, 'kind' | 'agent'>): string {
  return [step.kind, step.agent].filter(Boolean).join(' · ');
}

export function isStep(row: WorkflowTimelineRow): row is WorkflowTimelineStep { return row.type === 'step'; }
export function isEvent(row: WorkflowTimelineRow): row is WorkflowTimelineEvent { return row.type === 'event'; }
export function isFan(row: WorkflowTimelineRow): row is WorkflowTimelineFan { return row.type === 'fan'; }

/** The last attempt of each step id, across the main list and every
 *  parallel lane: what the graph paints each node with. A step that has
 *  not been reached has no entry. */
export function lastAttempts(rows: WorkflowTimelineRow[]): Map<string, WorkflowTimelineStep> {
  const out = new Map<string, WorkflowTimelineStep>();
  const visit = (list: WorkflowTimelineRow[]) => {
    for (const r of list) {
      if (r.type === 'step') out.set(r.step, r);
      else if (r.type === 'fan') r.lanes.forEach((l) => visit(l.rows));
    }
  };
  visit(rows);
  return out;
}
