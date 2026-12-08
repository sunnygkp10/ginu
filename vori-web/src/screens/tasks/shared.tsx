/**
 * Shared board/backlog vocabulary (task-board-and-backlog, boardbuild):
 * everything both `screens/tasks/TasksScreen.tsx` (the Board tab) and
 * `screens/backlog/BacklogScreen.tsx` (the Backlog tab, embedded inside
 * it) read the same way — the lane classifier, the project resolver, the
 * card, the detail popup, the edit/delete modals, the executor picker.
 * Pulled out to its own module rather than one screen importing from the
 * other: TasksScreen now RENDERS BacklogScreen inside its own tabpanel
 * (the two-tabs shape, §3.1), and a screen importing its own child would
 * be a real import cycle, not just an awkward one.
 */

import { useEffect, useRef, useState } from 'react';
import type { AgentRecord } from 'vori-types';
import { pendingAct } from '../../components/pendingAction';
import { ConfirmDialog } from '../../components/ConfirmDialog';
import { useExtensions } from '../../store/slices';
import { useWired } from '../../store/wired';
import { Tag } from '../../components/Tag';
import { outcomeKey } from './outcome';
import { offerUndo } from './taskUndo';

export type Lane = 'queued' | 'running' | 'blocked' | 'done';

/** a lane waiting out its engine's usage limit: `parked` with a reason
 *  (vori/limitwatch.py). Stays in the running lane — it comes back on its
 *  own — but reads as paused, never as live work. */
export function isPaused(r: AgentRecord): boolean {
  return r.status === 'parked' && !!r.paused_reason;
}

/** `paused: usage limit, resumes ~2:30` — the clock is the watcher's
 *  current guess, so the phrase moves when it does */
export function pausedPhrase(r: AgentRecord): string {
  const at = r.resume_at
    ? new Date(r.resume_at * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
    : '';
  return `paused: ${r.paused_reason}${at ? `, resumes ~${at}` : ''}`;
}

/** `Can be reopened until 14:30` — a finished lane a follow-up can still reopen
 *  on its own session, worktree and branch (lane reuse). The server decides
 *  the clock (`resumable_until`, 0 when it cannot); past it, nothing shows. */
export function resumablePhrase(r: AgentRecord, nowS: number = Date.now() / 1000): string {
  const until = r.resumable_until ?? 0;
  if (!until || until <= nowS) return '';
  const at = new Date(until * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  return `Can be reopened until ${at}`;
}

/** a closed agent run whose work is waiting on the user's review: the cards
 *  the board's Review column holds, apart from the Done column's finished work */
export function needsReview(r: AgentRecord): boolean {
  return lane(r) === 'done' && r.status !== 'done' && outcomeKey(r) === 'awaiting_review';
}

export function lane(r: AgentRecord): Lane | null {
  if (r.status === 'spawned' || r.status === 'running' || isPaused(r)) return 'running';
  if (r.status === 'blocked') return 'blocked';
  if (r.status === 'queued') return null;
  // anything else — including a status this build doesn't recognise yet —
  // folds into DONE rather than vanishing (R4): a card with a visible but
  // unfamiliar status is safer than one silently dropped off the board.
  return 'done';
}

/** `?project=a,b` → the set of slugs the board filters to. An empty set
 *  means no filter at all, which is also what a missing param, an empty
 *  one and a string of nothing but separators mean — a URL that fails to
 *  name a project shows every project rather than an empty board. */
export function parseProjectFilter(raw: string | null): Set<string> {
  return new Set((raw ?? '').split(',').map((s) => s.trim()).filter(Boolean));
}

/** the set back to a URL value — sorted, so the same filter is the same
 *  link however it was clicked together, and '' for "no param". */
export function serializeProjectFilter(slugs: Set<string>): string {
  return Array.from(slugs).sort().join(',');
}

/** a closed agent run the user has not looked at yet — reminders close
 *  by the user's own hand, so they are seen by definition */
export function unseen(r: AgentRecord): boolean {
  return lane(r) === 'done' && r.status !== 'done' && !r.seen_at;
}

/** DONE's rolling 24h window, so finished work ages off the board on its own
 *  (R7) — no popup, no click. The same rule as `WorkerPool.tasks_page`
 *  (kept in step by `scripts/test_tasks_page.py`):
 *   - the time is `terminal_at || done_at || updated_at` — not `updated_at`
 *     alone, which every save bumps (the Jira issue-resurrection bug), but it
 *     is the last resort, so a record with no terminal stamp ages out instead
 *     of staying forever;
 *   - a ticked reminder (`status: 'done'`) is not finished work and is never
 *     in the lane;
 *   - a record with no clock at all is out.
 *  What the window excludes is what History (`?tab=history`) serves — nothing
 *  is dropped, only relocated. */
const DONE_WINDOW_S = 24 * 3600;
export function inFinishedWindow(r: AgentRecord, nowS: number = Date.now() / 1000): boolean {
  if (r.status === 'done') return false;
  const t = r.terminal_at || r.done_at || r.updated_at || 0;
  return t !== 0 && nowS - t < DONE_WINDOW_S;
}

/** DONE's two sub-groups (R8): finished work reads as news, a failure or
 *  a cancellation reads as a fact that stays flagged — it never fades to
 *  the same dim, forgettable treatment a finished card gets once seen.
 *  `finished`/`done` (a ticked reminder) are the only "finished" statuses;
 *  everything else that lands in DONE — including an unrecognised status
 *  T3.3 folds in — is "failed" for styling purposes. Exported so History
 *  (T6.1) colours its status column by the same split, not a second one. */
export function doneGroup(r: AgentRecord): 'finished' | 'failed' {
  return r.status === 'finished' || r.status === 'done' ? 'finished' : 'failed';
}

/** the archive's id for the run that did the work (stamped at spawn;
 *  the fallback matches the agents screen's own derivation) */
export function runIdOf(r: AgentRecord): string {
  return r.run_id || `${r.label}@${Math.floor(r.spawned_at ?? 0)}`;
}

/** a diff waits for review: closed, on a worktree, with something on
 *  the branch or loose on disk — the server's own predicate, near enough */
export function reviewable(r: AgentRecord): boolean {
  return lane(r) === 'done' && r.status !== 'done' && !!r.worktree_path
    && ((r.commits ?? 0) > 0 || (r.dirty_files ?? 0) > 0);
}

const PRIORITY_BAND: Record<string, number> = { high: 0, normal: 1, low: 2 };

/** priority band, then the user's explicit order, then queued_at */
export function queueSort(a: AgentRecord, b: AgentRecord): number {
  const band = (PRIORITY_BAND[a.priority ?? 'normal'] ?? 1)
    - (PRIORITY_BAND[b.priority ?? 'normal'] ?? 1);
  if (band) return band;
  const ka = a.sort_key || a.queued_at || 0;
  const kb = b.sort_key || b.queued_at || 0;
  return ka - kb;
}

/** Backlog › No project: priority band, then the user's explicit order, then
 *  NEWEST created first (the oldest-first lists were
 *  entirely stale). `sort_key` and `queued_at` are both timestamps, so one
 *  descending key serves a dragged row and a fresh one alike. */
export function looseSort(a: AgentRecord, b: AgentRecord): number {
  const band = (PRIORITY_BAND[a.priority ?? 'normal'] ?? 1)
    - (PRIORITY_BAND[b.priority ?? 'normal'] ?? 1);
  if (band) return band;
  return (b.sort_key || b.queued_at || 0) - (a.sort_key || a.queued_at || 0);
}

export function ago(ts?: number): string {
  if (!ts) return '';
  const s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  if (s < 86400) return `${Math.floor(s / 3600)}h`;
  return `${Math.floor(s / 86400)}d`;
}

export function span(from?: number, to?: number): string {
  if (!from || !to || to < from) return '';
  const s = Math.floor(to - from);
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

/** `today 14:20`, or the date when it was not today */
export function whenAt(ts?: number): string {
  if (!ts) return '';
  const d = new Date(ts * 1000);
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, '0');
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  if (d.toDateString() === now.toDateString()) return `today ${hm}`;
  return `${d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })} ${hm}`;
}

export function ExecutorChip({ r }: { r: AgentRecord }) {
  const me = r.executor === 'me';
  return (
    <Tag tone={me ? 'status' : 'neutral'} color="listening" className="shrink-0">
      {me ? 'me' : (r.executor || r.role || 'assistant')}
    </Tag>
  );
}

/** the running dot: 6px, --thinking, a 3s opacity pulse — the board's
 *  only motion, opacity-only, off under prefers-reduced-motion */
export function RunningDot() {
  return (
    <span aria-hidden className="vori-task-pulse inline-block shrink-0 rounded-pill"
          style={{ width: 6, height: 6, background: 'var(--thinking)' }} />
  );
}

/** the six spine roles, in spine order — the fallback for a backend that
 *  hasn't seeded `extensions.agents` yet, so the picker never renders
 *  without a team behind it */
const SYSTEM_EXECUTORS = ['assistant', 'specialist', 'lead', 'analyst', 'reviewer', 'planner'];

/** task-core step 9b: the picker's options come from the agent registry
 *  (the same slice `AgentsListScreen` reads), not a compiled-in list — a
 *  newly defined agent appears here with no code change. `me` is not a
 *  registry row (it means "my own reminder," not an agent's job) and is
 *  always first. The value stored is the row's slug (0035: bindings hold
 *  ids, never display names); a bare slug only resolves at the door once
 *  9a lands for an agent whose slug differs from its word, but submitting
 *  the word instead would be the wrong fix */
export function useExecutorOptions(): Array<{ value: string; label: string }> {
  const agentRows = useExtensions((s) => s.data.agents ?? []);
  // The same two-pass rule `roles._table()` applies on the Python side:
  // the spine first, the user's own on top. The spine half is NOT filtered
  // by `enabled` — roles.py never filters it either, because a table
  // missing a slot is a spawn with no tier behind its label. And the
  // fallback fires when the registry carries no SPINE rows, not merely
  // when it is empty: a registry holding one custom agent and no seeded
  // system rows would otherwise drop the six off the picker entirely.
  const spineRows = agentRows.filter(
    (r) => r.system === true && SYSTEM_EXECUTORS.includes(r.slug));
  const spine = spineRows.length > 0
    ? SYSTEM_EXECUTORS
        .map((w) => spineRows.find((r) => r.slug === w))
        .filter((r): r is NonNullable<typeof r> => !!r)
        .map((r) => ({ value: r.slug, label: r.name || r.slug }))
    : SYSTEM_EXECUTORS.map((w) => ({ value: w, label: w }));
  const users = agentRows
    .filter((r) => r.system !== true && r.enabled !== false)
    .map((r) => ({ value: r.slug, label: r.name || r.slug }));
  return [{ value: 'me', label: 'me' }, ...spine, ...users];
}

/** Delete asks first, always — a plain warning naming the task, never a
 *  silent removal. Board-only: it says so, because that's the one thing
 *  a person reaching for delete on a finished task most needs to hear. */
export function ConfirmDeleteTaskModal({ r, onClose, onDeleted }: { r: AgentRecord | null; onClose: () => void; onDeleted?: () => void }) {
  const deleteWired = useWired({ acts: ['task_delete'] });
  const lastR = useRef<AgentRecord | null>(r);
  if (r) lastR.current = r;
  const rec = lastR.current;
  const [why, setWhy] = useState('');
  useEffect(() => { if (r) setWhy(''); }, [r]);
  if (!rec) return null;
  const bound = rec.status === 'queued' && !!rec.project_slug && !!rec.task_line_id;

  return (
    <ConfirmDialog open={r !== null} onClose={onClose}
                   ariaLabel={`delete ${rec.title || rec.label}`}
                   title={<>Delete “{rec.title || rec.label}”?</>}
                   variant="danger" confirmLabel="Delete" confirmDisabled={!deleteWired.wired}
                   onConfirm={() => pendingAct('task_delete', { label: rec.label }, (ok, whyNot, data) => {
                     if (ok) {
                       // a queued project task also loses its tasks.md line: say so, and offer it back
                       if (bound) offerUndo(rec.title || rec.label, rec.project_slug ?? '', data);
                       onClose(); onDeleted?.();
                     }
                     else setWhy(whyNot);
                   })}>
      <p className="text-body text-fg-muted">
        {bound
          ? <>This deletes the task and removes its line from {rec.project_slug}’s task list. You can undo it right after.</>
          : <>This deletes the task. It does not touch its branch or worktree — any
            work it already did on disk or in git stays exactly where it is.</>}
      </p>
      {why && (
          // The creation/edit door's refusals are multi-line on purpose —
          // they list the project's open task lines so you can pick one
          // (task-core-design.md §A). Collapsed onto one line the listing
          // is unreadable, which turns a helpful refusal back into a wall.
          <span className="whitespace-pre-line font-mono text-body"
                style={{ color: 'var(--error)' }}>{why}</span>
        )}
    </ConfirmDialog>
  );
}
