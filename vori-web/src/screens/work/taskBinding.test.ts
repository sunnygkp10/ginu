/**
 * `taskRecordFor`'s resolution predicate, pinned as a truth table over its
 * two conjuncts (project-string equality, task_line_id equality). The
 * project fixed at commit b4d83488 required both to hold, which failed
 * closed on the 253/254 records whose `project` field is empty — this test
 * exists so a future edit can't reintroduce that AND and still pass.
 */
import { describe, expect, test } from 'vitest';
import type { AgentRecord, WorkTaskRow } from 'vori-types';
import { taskRecordFor } from './taskBinding';

const row = (task_line_id: string): WorkTaskRow => ({
  n: 1, task_line_id, title: 'Task', done: false, heading: '', line_from: 1, line_to: 1, board: '',
});
// No `project` on the record any more: unified-state Phase 1 deleted
// `TaskRecord.project` outright. The truth table below therefore varies the
// project *argument* to `taskRecordFor`, which is the only project left in this
// call — and the point of every row is that varying it changes nothing, because
// decision 0035 binds on the id or refuses.
const agent = (task_line_id: string): AgentRecord => ({
  label: 'record-1', task_line_id, title: 'Task', status: 'queued', executor: 'assistant',
}) as unknown as AgentRecord;

describe('taskRecordFor — project/id truth table', () => {
  test('project matches, id matches: resolves', () => {
    const bound = agent('line-1');
    expect(taskRecordFor(row('line-1'), 'retry', { bound })).toBe(bound);
  });

  test('project differs, id matches: still resolves — id alone is the binding', () => {
    // The case that pins the fix: production left `project` empty on almost
    // every record, which is why the field is gone entirely — so a match here
    // must not depend on the project in any form, argument included.
    const bound = agent('line-1');
    expect(taskRecordFor(row('line-1'), 'a-different-project', { bound })).toBe(bound);
  });

  test('project matches, id differs: no resolution', () => {
    const bound = agent('line-2');
    expect(taskRecordFor(row('line-1'), 'retry', { bound })).toBeUndefined();
  });

  test('project differs, id differs: no resolution', () => {
    const bound = agent('line-2');
    expect(taskRecordFor(row('line-1'), 'a-different-project', { bound })).toBeUndefined();
  });
});
