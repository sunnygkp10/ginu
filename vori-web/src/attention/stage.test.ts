/**
 * The stage reads the server's ranked `items` and invents nothing, and falls
 * back to the safe live gates against a backend that has no `items`.
 */
import { describe, expect, test } from 'vitest';
import type { AttentionRow, PermissionAsk, ServiceNotice } from 'vori-types';
import { countActionable, deriveFallback, deriveStageItems, openingOf } from './stage';

const row = (over: Partial<AttentionRow> = {}): AttentionRow => ({
  id: 'att_aaaaaaaaaaaa', action: 'Review the engine-switching research', kind: 'review',
  why: 'the lane produced a spec', ref: '', goal_kind: '', goal_id: '', source_kind: 'lane',
  source_id: 'run1', parts: [], n_parts: 0, done_when: 'manual', due_at: 0, not_before: 0,
  facts: {}, state: 'open', raised_at: 100, seen_at: 0, closed_at: 0, closed_by: '', closed_note: '',
  ...over,
});

describe('deriveStageItems', () => {
  test('keeps the server order and shows the action as the headline', () => {
    const items = deriveStageItems([
      row({ id: 'att_bbbbbbbbbbbb', action: 'Book the piano tuner', kind: 'do' }),
      row({ id: 'att_cccccccccccc', action: 'Acknowledge the scan', kind: 'acknowledge' }),
    ]);
    expect(items.map((i) => i.text)).toEqual(['Book the piano tuner', 'Acknowledge the scan']);
    expect(items[0]).toMatchObject({ kind: 'do', live: false, gate: '', why: 'the lane produced a spec' });
  });

  test('a row with no action or no id is skipped, not drawn blank', () => {
    expect(deriveStageItems([row({ action: '' }), row({ id: '' })])).toEqual([]);
  });

  test('no rows in, no items out: nothing is made up from a finished lane', () => {
    expect(deriveStageItems([])).toEqual([]);
    expect(deriveStageItems(undefined)).toEqual([]);
  });

  test('a permission row carries its pending ask and its irreversible fact', () => {
    const ask = { agent: 'a', action_class: 'push', obj: 'git push', irreversible: true, asked_at: 7,
                  tool_input: {}, tool: 'Bash', can_always: false } as PermissionAsk;
    const [it] = deriveStageItems(
      [row({ id: 'perm:a:7', action: 'Approve git push', kind: 'approve', facts: { live: true, irreversible: true } })],
      [ask]);
    expect(it).toMatchObject({ gate: 'permission', live: true, irreversible: true, ask });
  });

  test('live gates take their act arguments from the id', () => {
    const items = deriveStageItems([
      row({ id: 'trigger:flaky', action: 'Fix or pause the failing trigger flaky', kind: 'do' }),
      row({ id: 'notice:relay', action: 'Acknowledge the notice: Slow', kind: 'acknowledge', ref: 'https://ginu.ai/s' }),
      row({ id: 'blocked:lane-7', action: 'Answer lane-7: Which branch?', kind: 'answer' }),
    ]);
    expect(items[0].triggerSlug).toBe('flaky');
    expect(items[1]).toMatchObject({ noticeId: 'relay', url: 'https://ginu.ai/s' });
    expect(items[2].taskLabel).toBe('lane-7');
  });

  test('a notice whose ref is not https gets no details link', () => {
    const [it] = deriveStageItems([row({ id: 'notice:x', action: 'Acknowledge x', kind: 'acknowledge', ref: 'javascript:alert(1)' })]);
    expect(it.url).toBeUndefined();
  });
});

describe('deriveFallback — a backend with no items', () => {
  const ask = (over: Partial<PermissionAsk> = {}) => ({
    agent: 'a', action_class: 'push', obj: 'git push', irreversible: false, asked_at: 5,
    tool_input: {}, tool: 'Bash', can_always: false, ...over,
  }) as PermissionAsk;
  const notice: ServiceNotice = { id: 'relay', severity: 'warning', title: 'Phone connections are slow',
    body: 'Desktop is fine.', starts: '2026-10-06T00:00:00Z', ends: '2099-01-01T00:00:00Z' };

  test('shows asks, consent, blocked questions and notices, as actions, notices first', () => {
    const items = deriveFallback([ask()], { label: 'x', obj: 'do a thing' },
      [{ label: 'lane-7', title: 'Lane', question: 'Which branch?', since: 10 }], [notice]);
    expect(items.map((i) => [i.gate, i.text])).toEqual([
      ['notice', 'Phone connections are slow'],
      ['consent', 'Answer the consent for do a thing'],
      ['permission', 'Approve git push'],
      ['blocked', 'Answer lane-7: Which branch?'],
    ]);
  });

  test('an irreversible ask sorts ahead of an older plain one', () => {
    const items = deriveFallback([ask({ asked_at: 1 }), ask({ agent: 'b', asked_at: 9, irreversible: true })], null);
    expect(items.map((i) => i.id)).toEqual(['perm:b:9', 'perm:a:1']);
  });

  test('nothing in, nothing out', () => {
    expect(deriveFallback([], null)).toEqual([]);
  });
});

describe('countActionable', () => {
  test('counts only approvals and answers: what a lane is stopped on', () => {
    const items = deriveStageItems([
      row({ id: 'perm:a:1', action: 'Approve x', kind: 'approve' }),
      row({ id: 'blocked:l', action: 'Answer l', kind: 'answer' }),
      row({ kind: 'review' }),
      row({ id: 'att_dddddddddddd', kind: 'do', action: 'Call the bank' }),
      row({ id: 'att_eeeeeeeeeeee', kind: 'acknowledge', action: 'Acknowledge y' }),
    ]);
    expect(countActionable(items)).toBe(2);
  });

  test('a stored att_ row of kind answer or approve is not counted: it waits in the bell, not on Live', () => {
    const items = deriveStageItems([
      row({ id: 'att_ffffffffffff', kind: 'answer', source_kind: 'janitor' }),
      row({ id: 'att_gggggggggggg', kind: 'approve' }),
      row({ id: 'perm:a:1', action: 'Approve x', kind: 'approve' }),
    ]);
    expect(items).toHaveLength(3);
    expect(countActionable(items)).toBe(1);
  });
});

describe('openingOf', () => {
  const it = (over: Partial<AttentionRow>) => deriveStageItems([row(over)])[0];
  test('a route, a link and a task label each open their own way', () => {
    expect(openingOf(it({ ref: '/notes/spec' }))).toEqual({ to: 'route', path: '/notes/spec' });
    expect(openingOf(it({ ref: 'workflow-proposal:design-build' })))
      .toEqual({ to: 'route', path: '/extensions/workflows/proposals/design-build' });
    expect(openingOf(it({ ref: 'https://example.com/x' }))).toEqual({ to: 'link', url: 'https://example.com/x' });
    expect(openingOf(it({ ref: 'recwire' }))).toEqual({ to: 'task', label: 'recwire' });
    expect(openingOf(it({ ref: '' }))).toEqual({ to: 'none' });
  });
});
