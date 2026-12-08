import { describe, expect, test } from 'vitest';
import type { AgentRecord } from 'vori-types';
import { deriveBlocked } from './taskNews';

const record = (over: Partial<AgentRecord>): AgentRecord => ({
  label: 'r1', title: 'Task', status: 'blocked', updated_at: 100,
  ...over,
}) as AgentRecord;

describe('deriveBlocked', () => {
  test('a task blocked on a question is admitted, with its question', () => {
    const items = deriveBlocked({
      r1: record({ question: 'Which branch?', blocked_since: 50 }),
    });
    expect(items).toEqual([{ label: 'r1', title: 'Task', question: 'Which branch?', since: 50 }]);
  });

  test('a finished record never appears here', () => {
    expect(deriveBlocked({ r1: record({ status: 'finished' }) })).toEqual([]);
  });

  test('a block that is a pending permission ask is left to the ask\'s own card', () => {
    const agents = { r1: record({ question: 'permission to push' }) };
    expect(deriveBlocked(agents, new Set(['r1']))).toEqual([]);
  });

  test('the server\'s needs_you flag is not consulted: blocked is blocked', () => {
    expect(deriveBlocked({ r1: record({ needs_you: undefined }) })).toHaveLength(1);
  });

  test('terminal records of every kind never appear, flagged or not', () => {
    const agents = Object.fromEntries(
      ['finished', 'failed', 'cancelled', 'orphaned', 'done'].map((st) =>
        [st, record({ label: st, status: st, needs_you: true, follow_up: 'merge it' })]));
    expect(deriveBlocked(agents)).toEqual([]);
  });
});
