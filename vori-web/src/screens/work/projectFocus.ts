import type { AgentRecord, ReviewSlice, StageName, WorkProject } from 'vori-types';

export const STAGES: StageName[] = ['research', 'requirements', 'design', 'tasks'];
export const STAGE_NAME: Record<StageName, string> = {
  research: 'Research', requirements: 'Requirements', design: 'Design', tasks: 'Tasks',
};

export type ProjectAction =
  | { kind: 'review'; stage: StageName; label: string }
  | { kind: 'note'; label: string }
  /** `status` is the pointed-to record's own status (task-board-and-backlog
   *  T5.4) — absent when the action opens the board in general rather than
   *  a specific task, which stays on the board. */
  | { kind: 'board'; label: string; task?: string; status?: string };

export function projectStageLabel(p: WorkProject): string {
  if (p.status === 'complete') return 'Complete';
  if (p.status === 'cancelled') return 'Cancelled';
  if (p.status === 'archived') return 'Archived';
  if (p.tasks.done > 0 && p.tasks.open === 0) return 'All tasks checked';
  if (!p.stages[p.stage]?.exists) return 'No stage files';
  return p.stages.tasks.state === 'accepted' ? 'Implementation' : STAGE_NAME[p.stage];
}

/** A reading of existing facts, never another workflow status. Worker
 * ownership requires a project id; no title/name matching at this seam. */
export function projectFocus(p: WorkProject, agents: Record<string, AgentRecord> | null, review: ReviewSlice | null) {
  // `a.project` is dead — empty on almost every live record and no longer
  // read anywhere (unified-state Phase 1/4). `project_slug` is resolved
  // server-side from `task_line_id` (§1.2c); an id that matches nothing
  // resolves to `''` and is not ours.
  const mine = (a: AgentRecord) => a.project_slug === p.slug;
  const records = Object.values(agents ?? {}).filter((a) => mine(a) && !a.closed_at);
  const running = records.filter((a) => a.status === 'running' || a.status === 'spawned');
  const blocked = records.find((a) => a.status === 'blocked');
  const failed = records.find((a) => a.status === 'failed' || a.status === 'orphaned');
  const finished = records.find((a) => a.status === 'finished');
  const yours = records.find((a) => a.status === 'queued' && a.executor === 'me');
  const queued = records.filter((a) => a.status === 'queued' && a.executor !== 'me');
  const reviewAgent = String(review?.active.agent ?? '');
  const reviewing = STAGES.find((s) => reviewAgent === `vori:projects/${p.slug}/${s}.md`);
  const hasReview = Boolean(review?.active.id || reviewAgent);
  const total = p.tasks.open + p.tasks.done;
  const complete = total > 0 && p.tasks.open === 0;
  const building = p.stages.tasks.state === 'accepted';
  const stage = p.stages[p.stage].exists ? (building ? 'Implementation' : STAGE_NAME[p.stage]) : 'No stage files';
  // stage files are optional guidelines, so no stage is ever "next" (design §5)
  const next = building ? 'Choose the next task on the board or in the list below.'
    : p.stages.tasks.exists ? 'Accept the task list to put open tasks on the board.'
    : 'Add a stage file when it helps, or just start on the tasks.';
  const activity = agents === null ? 'Worker status unavailable.'
    : running.length ? `${running.length} project worker${running.length === 1 ? '' : 's'} running.`
    : blocked ? 'A project worker is waiting for your answer.'
    : queued.length ? `${queued.length} queued; no project worker running.`
    : 'No project worker running.';
  const base = { stage, next, activity, reviewBusy: hasReview, reviewing,
    state: 'Draft available', you: `Review and refine the ${p.stage}.`, detail: '',
    tone: 'attention' as 'attention' | 'working' | 'quiet',
    action: { kind: 'review', stage: p.stage, label: `Review ${p.stage}` } as ProjectAction | null };

  if (p.status === 'archived') return { ...base, state: 'Archived', tone: 'quiet' as const,
    you: 'Read the files, or restore this project from its actions menu.', next: 'Restore returns the project to its previous outcome or active state.', action: null };
  if (p.status === 'complete' || p.status === 'cancelled') return { ...base,
    state: p.status === 'complete' ? 'Complete' : 'Cancelled', tone: 'quiet' as const,
    you: p.status === 'complete' ? 'You marked this effort complete.' : 'You decided not to pursue this effort.',
    detail: `${p.tasks.open} unchecked tasks retained. New runs require reopening; existing workers may finish.`,
    next: 'Read the files, or reopen from the project actions menu.', action: null };
  if (reviewing) return { ...base, state: `${STAGE_NAME[reviewing]} in review`,
    you: 'Read, correct and accept in the review editor beside this page.',
    detail: 'Use “Not now” there to park the review.', action: null };
  const attention = blocked ?? failed ?? finished ?? (building ? yours : undefined);
  if (attention) {
    const state = attention === blocked ? 'Needs your answer' : attention === failed ? 'Work stopped'
      : attention === finished ? 'Work to review' : 'Your task is next';
    const label = attention === blocked ? 'Answer blocker' : attention === failed ? 'Inspect failed task'
      : attention === finished ? 'Review finished work' : 'Open your task';
    const unblock = attention === blocked ? 'Answer this task so its worker can continue.'
      : attention === failed ? 'Inspect the failure before deciding whether to retry.'
      : attention === finished ? 'Review the changes before marking the task done.'
      : 'Complete your task, then mark it done on the board.';
    return { ...base, state, you: attention.title || attention.label, next: building ? unblock : next,
      detail: attention === blocked ? attention.question || 'Open the task to see what is needed.' : '',
      action: { kind: 'board' as const, label, task: attention.label, status: attention.status } };
  }
  if (running.length) return { ...base, state: 'Work running', tone: 'working' as const,
    you: 'Follow the running work on the board.', detail: running[0].title || running[0].label,
    action: { kind: 'board' as const, label: 'View running work', task: running[0].label, status: running[0].status } };
  if (complete) return { ...base, state: 'All tasks checked', tone: 'quiet' as const,
    you: 'All tasks are checked in the file.', next: 'Review the result, then mark the project complete from its actions menu.',
    action: { kind: 'board' as const, label: 'View task board' } };
  if (building) return { ...base, state: queued.length ? 'Ready to run' : 'Tasks remaining',
    you: queued.length ? 'Choose the next queued task on the board.' : 'Check the remaining tasks against the board.',
    action: { kind: 'board' as const, label: 'Open task board' } };
  if (!p.stages[p.stage]?.exists) return { ...base, state: 'No stage files yet',
    you: p.problem ? 'Add a stage file when it helps, or ask Ginu to start on the work.' : 'Write the problem this project should solve.',
    next: 'Add a stage file when it helps, or just start on the tasks.',
    action: { kind: 'note' as const, label: p.problem ? 'Edit project brief' : 'Write project brief' } };
  const parked = review?.pending?.some((r) => r.target.type === 'work' && r.target.project === p.slug && r.target.stage === p.stage);
  return { ...base, state: parked ? 'Review parked' : base.state,
    action: { kind: 'review' as const, stage: p.stage, label: `${parked ? 'Resume' : 'Review'} ${p.stage}` } };
}
