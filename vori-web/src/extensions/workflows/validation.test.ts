/**
 * `groupProblems`, tested as the pure function it is — every message shape
 * `workflow_validate.py` actually writes, per the module docstring's own
 * catalogue.
 */
import { describe, expect, test } from 'vitest';
import { groupProblems } from './validation';

const KNOWN = new Set(['triage', 'wake-user', 'missing-target']);

describe('groupProblems', () => {
  test('a "step `id`: ..." message groups under that step', () => {
    const g = groupProblems({ problems: ['step `triage` is a agent step with no `prompt` — a agent step cannot run without one'], warnings: [] }, KNOWN);
    expect(g.byStep.get('triage')).toHaveLength(1);
    expect(g.general).toHaveLength(0);
  });

  test('a "`id` sends to ..." message groups under the source step', () => {
    const g = groupProblems({
      problems: ["`triage` sends to `nowhere`, which doesn't exist"], warnings: [],
    }, KNOWN);
    expect(g.byStep.get('triage')).toHaveLength(1);
  });

  test('a message naming no known step id is general', () => {
    const g = groupProblems({
      problems: ['this workflow has steps but no `start`, so nothing says which one runs first'],
      warnings: [],
    }, KNOWN);
    expect(g.byStep.size).toBe(0);
    expect(g.general).toHaveLength(1);
  });

  test('problems come before warnings for the same step', () => {
    const g = groupProblems({
      problems: ['step `triage`: a problem'],
      warnings: ['step `triage` arms the trigger `missing`, which doesn\'t exist — create it before turning this workflow on'],
    }, KNOWN);
    expect(g.byStep.get('triage')).toEqual([
      'step `triage`: a problem',
      'step `triage` arms the trigger `missing`, which doesn\'t exist — create it before turning this workflow on',
    ]);
  });

  test('an id backtick-quoted but not a real step id falls through to general', () => {
    const g = groupProblems({ problems: ["`start` names `nowhere`, but this workflow has no steps"], warnings: [] }, KNOWN);
    expect(g.byStep.size).toBe(0);
    expect(g.general).toHaveLength(1);
  });

  test('a null/undefined report groups to nothing', () => {
    expect(groupProblems(null, KNOWN)).toEqual({ byStep: new Map(), general: [] });
    expect(groupProblems(undefined, KNOWN)).toEqual({ byStep: new Map(), general: [] });
  });
});
