/**
 * `siblingSteps`, tested as the pure function it is — the edge picker's
 * own scope, which must never cross a loop's boundary in either
 * direction (`workflow_validate._collect_scope`'s one `_Scope` per
 * `steps` list).
 */
import { describe, expect, test } from 'vitest';
import { siblingSteps } from './graph';
import type { WorkflowDefinition } from './graph';
import { LOOP, SEQUENCE } from './sampleGraphs';

describe('siblingSteps', () => {
  test('a top-level step may only target another top-level step', () => {
    const ids = siblingSteps(LOOP, 'list-repos').map((s) => s.id);
    expect(ids).toEqual(['each-repo', 'wrap-up']);
  });

  test('a step inside a loop body may only target its own siblings in that body', () => {
    const ids = siblingSteps(LOOP, 'scan').map((s) => s.id);
    expect(ids).toEqual(['note-it']);
  });

  test('excludes the step itself', () => {
    const ids = siblingSteps(SEQUENCE, 'gather').map((s) => s.id);
    expect(ids).not.toContain('gather');
  });

  test('an unknown step id resolves to no scope at all', () => {
    expect(siblingSteps(SEQUENCE, 'nowhere')).toEqual([]);
  });

  test('two untitled steps that fall back to the same label are still told apart (B10)', () => {
    const def: WorkflowDefinition = {
      name: 'dup', slug: 'dup', start: 'a',
      steps: [
        { id: 'a', kind: 'agent', agent: 'hard' },
        { id: 'b', kind: 'agent', agent: 'hard' },
        { id: 'c', kind: 'agent', agent: 'hard' },
      ],
    };
    const titles = siblingSteps(def, 'c').map((s) => s.title);
    expect(new Set(titles).size).toBe(titles.length);
    expect(titles).toEqual(['hard (a)', 'hard (b)']);
  });
});
