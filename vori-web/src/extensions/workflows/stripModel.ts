/**
 * The status strip's words (plan §4.3, D7), as one pure function so the
 * live and just-ended states are testable without rendering.
 *
 * Two sources: the live `ext_activity` row (state, step, step counts — it
 * updates every push) and `ext.workflow_run`'s detail (the last verdict, and
 * for a finished run its end state and reason). A live run reads the
 * activity row; a run that has gone from the activity slice reads the
 * detail, which is what the page remembered the run id for.
 */
import type { WorkflowRunDetail } from 'vori-types';
import { durationText, startedText, stateTone, stateWord, type StateTone } from './runModel';
import type { WorkflowRunActivity } from './types';

export interface StripModel {
  runId: string;
  /** the state key (`running`, `pausing`, `paused`, `done`, `failed` …) */
  state: string;
  tone: StateTone;
  /** true while the run is live — the strip carries its accent edge */
  live: boolean;
  /** line 1, after the state word: step, time, count */
  headline: string;
  /** line 2: the last finished step's verdict, or ''. */
  last: string;
}

type TitleOf = (stepId: string) => string;

/** "Pausing after Verify phase 2", "Paused" … for the live states that
 *  change what the step part of the sentence means. */
function liveState(live: WorkflowRunActivity): string {
  if (live.status === 'paused') return 'paused';
  if (live.pause && live.status === 'running') return 'pausing';
  return live.status;
}

function lastVerdict(detail: WorkflowRunDetail | undefined): string {
  const rows = detail?.timeline ?? [];
  for (let i = rows.length - 1; i >= 0; i--) {
    const r = rows[i];
    if (r.type !== 'step' || !r.verdict) continue;
    if (r.state === 'running' || r.state === 'waiting') continue;
    return `${r.title || r.step}: ${r.verdict}`;
  }
  return '';
}

export function stripModel(opts: {
  live: WorkflowRunActivity | undefined;
  detail: WorkflowRunDetail | undefined;
  titleOf: TitleOf;
  now?: number;
}): StripModel | null {
  const now = opts.now ?? Date.now();
  const { live, detail, titleOf } = opts;
  if (live) {
    const state = liveState(live);
    const cursors = live.steps ?? [];
    const side = cursors.length > 1;
    const step = side
      ? cursors.map((c) => titleOf(c.step)).join(', ')
      : live.step ? titleOf(live.step) : '';
    const held = Object.values(live.fans ?? {}).flatMap((f) => Object.values(f.branches ?? {}))
      .filter((b) => b === 'waiting-lock').length;
    const parts: string[] = [];
    if (state === 'pausing') parts.push(`Pausing after ${step || 'this step'}`);
    else if (side) parts.push(`${cursors.length} side by side: ${step}`);
    else if (step) parts.push(step);
    if (side && held) parts.push(`${held} waiting for the merge`);
    const secs = live.started_at ? now / 1000 - live.started_at : null;
    const elapsed = durationText(secs);
    if (elapsed) parts.push(`${elapsed} in`);
    if (live.step_count) {
      parts.push(`step ${Math.min(live.step_index + 1, live.step_count)} of ${live.step_count}`);
    }
    const started = live.started_at ? startedText(live.started_at, now) : '';
    if (started) parts.push(`started ${started}`);
    return {
      runId: live.run_id, state, tone: stateTone(state), live: true,
      headline: parts.join(' · '), last: lastVerdict(detail) || live.message || '',
    };
  }
  if (!detail) return null;
  const failedStep = [...(detail.timeline ?? [])].reverse()
    .find((r) => r.type === 'step' && (r.state === 'failed' || r.state === 'needs-human'));
  const at = failedStep && failedStep.type === 'step' ? failedStep.title || failedStep.step : '';
  const word = detail.status === 'failed' && at ? `at ${at}` : '';
  const parts: string[] = [];
  const tail = [word, detail.reason].filter(Boolean).join(': ');
  if (tail) parts.push(tail);
  const took = durationText(detail.duration_s);
  if (took) parts.push(`took ${took}`);
  if (detail.steps_total) parts.push(`${detail.steps_done} of ${detail.steps_total} steps`);
  return {
    runId: detail.run_id, state: detail.status, tone: stateTone(detail.status), live: false,
    headline: parts.join(' · '), last: lastVerdict(detail),
  };
}

export { stateWord };
