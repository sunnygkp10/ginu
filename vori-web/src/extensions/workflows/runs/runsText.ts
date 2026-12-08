/**
 * The words on a run list row (plan §4.1). Pure, so the list and its test
 * read the same thing.
 */
import { isLive, shownState, type WorkflowRunRow } from '../runModel';

function titles(run: WorkflowRunRow): string {
  return (run.current ?? []).map((c) => c.title || c.step).filter(Boolean).join(', ');
}

/** Line 2 of a run row: progress while live, the reason when it failed or
 *  stopped, the count when done. A reopened run adds "resumed ×N"; a run
 *  with several cursors says how many side by side. */
export function runDetailLine(run: WorkflowRunRow): string {
  const total = run.steps_total ?? 0;
  const done = run.steps_done ?? 0;
  const parts: string[] = [];
  const state = shownState(run);
  const side = (run.current ?? []).length;
  if (isLive(run.status)) {
    if (side > 1) parts.push(`${side} side by side`);
    else {
      const at = titles(run);
      parts.push(total > 0 ? `Step ${Math.min(done + 1, total)} of ${total}` : 'Running');
      if (at) parts.push(at);
    }
    if (state === 'checkpoint' && run.reason) parts.push(run.reason);
  } else if (run.status === 'failed' || run.status === 'needs-human') {
    parts.push(run.reason || (run.status === 'failed' ? 'Failed' : 'Needs you'));
  } else if (run.status === 'cancelled') {
    const at = titles(run);
    if (at) parts.push(`Stopped during “${at}”`);
    else if (run.reason && run.reason !== 'cancelled') parts.push(run.reason);
  } else if (run.status === 'done') {
    parts.push(total > 0 ? `${done} of ${total} steps` : 'Finished');
  } else if (run.status === 'ended' || run.status === 'no-record') {
    parts.push(total > 0 ? `${done} of ${total} steps before the record stopped` : 'No record of how it ended');
  } else if (run.reason) {
    parts.push(run.reason);
  }
  const n = run.reopened ?? 0;
  if (n > 0) parts.push(`resumed ×${n}`);
  return parts.join(' · ');
}
