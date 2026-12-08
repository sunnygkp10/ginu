/**
 * "Last run" for the step panel (plan §4.4): the most recent attempt of one
 * step in a run's timeline, whether it ran on the trunk or inside a parallel
 * branch. Pure, from `ext.workflow_run`'s detail.
 */
import type { WorkflowRunDetail, WorkflowTimelineStep } from 'vori-types';

export function lastAttempt(detail: WorkflowRunDetail | undefined,
                            stepId: string): WorkflowTimelineStep | null {
  let found: WorkflowTimelineStep | null = null;
  for (const row of detail?.timeline ?? []) {
    if (row.type === 'step') {
      if (row.step === stepId) found = row;
    } else if (row.type === 'fan') {
      for (const lane of row.lanes ?? []) {
        for (const r of lane.rows ?? []) {
          if (r.type === 'step' && r.step === stepId) found = r;
        }
      }
    }
  }
  return found;
}

const STATE_WORD: Record<string, string> = {
  ok: 'Pass', failed: 'Failed', running: 'Running', waiting: 'Waiting',
  'needs-human': 'Needs you', interrupted: 'Interrupted', cancelled: 'Stopped', ended: 'Ended, no record',
};

export function attemptWord(state: string): string {
  return STATE_WORD[state] ?? state;
}

export function attemptColor(state: string): string {
  if (state === 'ok') return 'var(--ok)';
  if (state === 'failed') return 'var(--error)';
  if (state === 'needs-human') return 'var(--speaking)';
  if (state === 'running') return 'var(--accent-text)';
  return 'var(--fg-muted)';
}
