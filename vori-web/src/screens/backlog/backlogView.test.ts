import { describe, expect, it } from 'vitest';
import type { AgentRecord } from 'vori-types';
import { agoWords, groupByPriority, matchesQuery, pageOf, rowLine } from './backlogView';

const rec = (label: string, o: Partial<AgentRecord> = {}): AgentRecord => ({ label, ...o } as AgentRecord);
// Local noon
const NOW = new Date(2026, 10, 14, 12, 0, 0).getTime() / 1000;

describe('matchesQuery', () => {
  const r = rec('relay-fix-7', { title: 'Fix the **Relay** drop' });
  it('matches everything on an empty or blank query', () => {
    expect(matchesQuery(r, '')).toBe(true);
    expect(matchesQuery(r, '   ')).toBe(true);
  });
  it('matches the title, case-insensitively', () => expect(matchesQuery(r, 'FIX THE')).toBe(true));
  it('matches the title as shown, across removed markup', () => expect(matchesQuery(r, 'the relay')).toBe(true));
  it('matches the label', () => expect(matchesQuery(r, 'fix-7')).toBe(true));
  it('does not match something in neither', () => expect(matchesQuery(r, 'gemma')).toBe(false));
  it('falls back to the label when the record has no title', () => {
    expect(matchesQuery(rec('only-label'), 'only')).toBe(true);
  });
});

describe('pageOf', () => {
  const rows = Array.from({ length: 25 }, (_, i) => rec(`t${i}`));
  it('is 1-based and rolls over at the page size', () => {
    expect(pageOf(rows, 't0', 10)).toBe(1);
    expect(pageOf(rows, 't9', 10)).toBe(1);
    expect(pageOf(rows, 't10', 10)).toBe(2);
    expect(pageOf(rows, 't24', 10)).toBe(3);
  });
  it('is 0 for a label that is absent', () => expect(pageOf(rows, 'nope', 10)).toBe(0));
  it('is 0 for an unusable page size', () => {
    expect(pageOf(rows, 't0', 0)).toBe(0);
    expect(pageOf(rows, 't0', -5)).toBe(0);
  });
});

describe('groupByPriority', () => {
  it('splits into High, Normal, Low with counts, keeping order inside a band', () => {
    const bands = groupByPriority([
      rec('a', { priority: 'low' }), rec('b'), rec('c', { priority: 'high' }),
      rec('d', { priority: 'normal' }), rec('e', { priority: 'high' }),
    ]);
    expect(bands.map((b) => b.heading)).toEqual(['High · 2', 'Normal · 2', 'Low · 1']);
    expect(bands.map((b) => b.rows.map((r) => r.label).join(''))).toEqual(['ce', 'bd', 'a']);
    expect(bands.map((b) => b.count)).toEqual([2, 2, 1]);
  });
  it('leaves an empty band out', () => {
    const bands = groupByPriority([rec('a', { priority: 'high' }), rec('b', { priority: 'low' })]);
    expect(bands.map((b) => b.priority)).toEqual(['high', 'low']);
  });
  it('gives a single band no heading at all', () => {
    const bands = groupByPriority([rec('a'), rec('b')]);
    expect(bands).toHaveLength(1);
    expect(bands[0].heading).toBeNull();
    expect(bands[0].count).toBe(2);
  });
  it('has no bands for no rows', () => expect(groupByPriority([])).toEqual([]));
});

describe('agoWords', () => {
  it('reads in words, singular and plural', () => {
    expect(agoWords(NOW - 30, NOW)).toBe('just now');
    expect(agoWords(NOW - 60, NOW)).toBe('1 minute ago');
    expect(agoWords(NOW - 5 * 60, NOW)).toBe('5 minutes ago');
    expect(agoWords(NOW - 3 * 3600, NOW)).toBe('3 hours ago');
    expect(agoWords(NOW - 2 * 86400, NOW)).toBe('2 days ago');
    expect(agoWords(NOW - 15 * 86400, NOW)).toBe('2 weeks ago');
    expect(agoWords(NOW - 90 * 86400, NOW)).toBe('3 months ago');
  });
});

describe('rowLine', () => {
  it('is created-ago then who it is for', () => {
    const l = rowLine(rec('a', { executor: 'developer', queued_at: NOW - 2 * 86400 }), NOW, true);
    expect(l.text).toBe('created 2 days ago · developer');
    expect(l.createdTitle).toMatch(/^\d{1,2} [A-Z][a-z]{2} \d{4}, \d{2}:\d{2}$/);
  });
  it('adds a due date, a priority beyond normal and comments', () => {
    expect(rowLine(rec('c', { executor: 'specialist', due: '2026-12-03', priority: 'high', comment_count: 2, queued_at: NOW - 60 }), NOW, true).text)
      .toBe('created 1 minute ago · specialist · due 3 Dec · High · 2 comments');
  });
  it('leaves the priority to the heading above when there is one; a reminder says so', () => {
    expect(rowLine(rec('m', { executor: 'me', priority: 'high', queued_at: NOW - 3600 }), NOW, false).text)
      .toBe('created 1 hour ago · reminder');
  });
  it('marks an overdue due date, and a due of today is not overdue', () => {
    expect(rowLine(rec('a', { executor: 'assistant', due: '2026-11-01' }), NOW, true))
      .toMatchObject({ overdue: true, context: 'assistant · overdue 1 Nov' });
    expect(rowLine(rec('a', { executor: 'assistant', due: '2026-11-14' }), NOW, true).overdue).toBe(false);
  });
  it('shows a malformed due string raw, never overdue; no date on the record leaves no created part', () => {
    expect(rowLine(rec('a', { executor: 'assistant', due: 'next week' }), NOW, true))
      .toMatchObject({ text: 'assistant · due next week', created: '', overdue: false });
  });
});
