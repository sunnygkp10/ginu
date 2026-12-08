import type { AgentRecord, WorkTaskRow } from 'vori-types';

/** A title is editable prose. The server's line id is the binding; a miss
 * or duplicate must not pick another runnable record (decision 0035).
 * `rec.project` is unreliable — it's empty on almost every record the
 * creation door produces — so this resolves by `task_line_id` alone, the
 * same rule `Work.project_of_line` and every correct Python-side reader
 * already use. */
export function taskRecordFor(row: WorkTaskRow, _project: string, agents: Record<string, AgentRecord>) {
  if (!row.task_line_id) return undefined;
  const matches = Object.values(agents).filter((a) =>
    a.task_line_id === row.task_line_id && !a.closed_at);
  return matches.length === 1 ? matches[0] : undefined;
}

/** task-board-and-backlog T5.4, repointed for the two-tab board (boardbuild):
 * a `queued` record lives on the Backlog tab, not the board — every other
 * status (including unresolved) stays on the Board tab. Both are `/tasks`
 * now (`?tab=backlog` is the one difference); the one rule behind every
 * board/backlog link in Work. */
export function boardPath(projectSlug: string, status: string | undefined, task?: string): string {
  const qs = `project=${encodeURIComponent(projectSlug)}${task ? `&task=${encodeURIComponent(task)}` : ''}`;
  return status === 'queued' ? `/tasks?tab=backlog&${qs}` : `/tasks?${qs}`;
}

/** Whether Run is offered on a row: open, bound by its line id, still queued
 *  and not the user's own task. One rule for the per-row button and Run next. */
export function runnableRecord(row: WorkTaskRow, project: string, agents: Record<string, AgentRecord>) {
  const rec = taskRecordFor(row, project, agents);
  return !row.done && rec && rec.executor !== 'me' && rec.status === 'queued' ? rec : undefined;
}

/** "Next" (design §4): the first not-done row in file order that Run is
 *  offered on. */
export function nextRunnable(rows: WorkTaskRow[], project: string, agents: Record<string, AgentRecord>): WorkTaskRow | undefined {
  return rows.find((r) => runnableRecord(r, project, agents));
}

/** Why Run next is off, or '' when it is on. Checked in the order a person
 *  would fix them: the project, then the board, then what is left. */
export function runNextReason(rows: WorkTaskRow[], status: string, next: WorkTaskRow | undefined): string {
  if (status !== 'active') return 'Reopen the project to run tasks.';
  if (next) return '';
  if (!rows.some((r) => !r.done && r.board)) return 'Accept the task list to put tasks on the board.';
  return 'Nothing queued to run.';
}

/** Delete is refused while a worker holds the task (the server refuses the
 *  same set, plus `idle`). */
export function deleteBlocked(row: WorkTaskRow, project: string, agents: Record<string, AgentRecord>): boolean {
  const s = taskRecordFor(row, project, agents)?.status ?? row.board;
  return ['running', 'spawned', 'blocked', 'idle'].includes(s);
}
