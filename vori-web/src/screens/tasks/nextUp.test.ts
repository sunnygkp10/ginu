import { expect, test } from 'vitest';
import type { AgentRecord, WorkProject } from 'vori-types';
import { dueWithin, nextUpRecords } from './nextUp';
import { inFinishedWindow } from './shared';

const rec = (c: Partial<AgentRecord>): AgentRecord => ({
  label: 'x', title: 'x', task: '', status: 'queued', executor: 'assistant', priority: 'normal',
  project_slug: '', task_line_id: '', due: '', ...c,
}) as AgentRecord;

const proj = (slug: string, lines: Array<[string, boolean]>, c: Partial<WorkProject> = {}): WorkProject => ({
  slug, name: slug, status: 'active', updated_at: 1,
  tasks: { done: 0, open: 0, board_open: 0, rows: lines.map(([id, done], i) => ({
    n: i, task_line_id: id, title: `line ${id}`, done, heading: '', line_from: i, line_to: i, board: '' })) },
  ...c,
}) as WorkProject;

const NOW = new Date(2026, 10, 12, 12, 0, 0);   // 12 Nov 2026

test('dueWithin counts overdue, today and up to seven days out; a non-date is never due', () => {
  expect(dueWithin('2026-11-01', 7, NOW)).toBe(true);    // overdue
  expect(dueWithin('2026-11-12', 7, NOW)).toBe(true);
  expect(dueWithin('2026-11-19', 7, NOW)).toBe(true);
  expect(dueWithin('2026-11-20', 7, NOW)).toBe(false);
  expect(dueWithin('2026-11-19T09:00:00', 7, NOW)).toBe(true);
  expect(dueWithin('soon', 7, NOW)).toBe(false);
  expect(dueWithin('', 7, NOW)).toBe(false);
  expect(dueWithin(undefined, 7, NOW)).toBe(false);
});

test('each active project contributes its first open runnable line, in file order', () => {
  const a = rec({ label: 'a1', task_line_id: 'l1', project_slug: 'p' });
  const b = rec({ label: 'a2', task_line_id: 'l2', project_slug: 'p' });
  const agents = { a1: a, a2: b };
  // l1 is done, so the first RUNNABLE line is l2
  const out = nextUpRecords({
    records: [a, b], agents, projects: [proj('p', [['l1', true], ['l2', false]])], activeSlug: '', now: NOW,
  });
  expect(out.map((r) => r.label)).toEqual(['a2']);
});

test('a reminder is never a project\'s Run-next, and an archived project contributes nothing', () => {
  const me = rec({ label: 'm', task_line_id: 'l1', project_slug: 'p', executor: 'me' });
  const old = rec({ label: 'o', task_line_id: 'l9', project_slug: 'old' });
  const out = nextUpRecords({
    records: [me, old], agents: { m: me, o: old },
    projects: [proj('p', [['l1', false]]), proj('old', [['l9', false]], { status: 'archived' })],
    activeSlug: '', now: NOW,
  });
  expect(out).toEqual([]);
});

test('the voice-active project first, then by updated_at; loose due tasks after, newest created first, undated never', () => {
  const w = rec({ label: 'w', task_line_id: 'lw', project_slug: 'website' });
  const r = rec({ label: 'r', task_line_id: 'lr', project_slug: 'relay' });
  const old = rec({ label: 'old', due: '2026-11-13', queued_at: 10 });
  const fresh = rec({ label: 'fresh', due: '2026-11-14', queued_at: 20 });
  const undated = rec({ label: 'undated', queued_at: 30 });
  const far = rec({ label: 'far', due: '2027-01-01', queued_at: 40 });
  const records = [w, r, old, fresh, undated, far];
  const agents = Object.fromEntries(records.map((x) => [x.label, x]));
  const projects = [proj('website', [['lw', false]], { updated_at: 99 }), proj('relay', [['lr', false]], { updated_at: 1 })];
  expect(nextUpRecords({ records, agents, projects, activeSlug: 'relay', now: NOW }).map((x) => x.label))
    .toEqual(['r', 'w', 'fresh', 'old']);
  expect(nextUpRecords({ records, agents, projects, activeSlug: '', now: NOW }).map((x) => x.label))
    .toEqual(['w', 'r', 'fresh', 'old']);
});

test('a card the filters hide is not Next up, even when it is the project\'s Run-next', () => {
  const a = rec({ label: 'a', task_line_id: 'l1', project_slug: 'p' });
  expect(nextUpRecords({
    records: [], agents: { a }, projects: [proj('p', [['l1', false]])], activeSlug: '', now: NOW,
  })).toEqual([]);
});

// inFinishedWindow agrees with WorkerPool.tasks_page (scripts/test_tasks_page.py)
test('inFinishedWindow: the server\'s Done rule — terminal || done || updated, reminders out, clockless out', () => {
  const now = 1_000_000;
  const f = (c: Partial<AgentRecord>) => inFinishedWindow(rec({ status: 'finished', ...c }), now);
  expect(f({ terminal_at: now - 60 })).toBe(true);
  expect(f({ terminal_at: now - 25 * 3600 })).toBe(false);
  expect(f({ terminal_at: 0, done_at: now - 60 })).toBe(true);
  expect(f({ terminal_at: 0, done_at: 0, updated_at: now - 60 })).toBe(true);
  expect(f({ terminal_at: 0, done_at: 0, updated_at: 0 })).toBe(false);
  expect(f({ status: 'done', terminal_at: now - 60 })).toBe(false);
});
