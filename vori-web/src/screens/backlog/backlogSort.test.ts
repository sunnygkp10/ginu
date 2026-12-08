import { beforeEach, describe, expect, it } from 'vitest';
import type { AgentRecord } from 'vori-types';
import {
  DEFAULT_SORT, SORTS, SORT_LABEL, SORT_OPTIONS, clearSort, loadSort, parseSort, saveSort, sortRows,
} from './backlogSort';

const rec = (label: string, o: Partial<AgentRecord> = {}): AgentRecord => ({ label, ...o } as AgentRecord);
const fixture = [
  rec('a', { title: 'Charlie', queued_at: 30, priority: 'low', due: '2026-12-01' }),
  rec('b', { title: 'alpha', queued_at: 10, priority: 'high' }),
  rec('c', { title: 'Bravo', queued_at: 20, priority: 'normal', due: '2026-11-01T09:00' }),
  rec('d', { title: 'delta', queued_at: 40, priority: 'high', due: 'soon' }),
];
const order = (s: Parameters<typeof sortRows>[1]) => sortRows(fixture, s).map((r) => r.label).join('');

describe('backlogSort', () => {
  beforeEach(() => localStorage.clear());

  it('parseSort("default") is null: the option is never a stored sort', () => {
    expect(parseSort(DEFAULT_SORT)).toBeNull();
    expect(parseSort('default')).toBeNull();
    expect(parseSort('bogus')).toBeNull();
    expect(parseSort(null)).toBeNull();
    expect(parseSort('title')).toBe('title');
  });

  it('offers Folder order first, labelled, ahead of every real sort', () => {
    expect(SORT_OPTIONS[0]).toBe('default');
    expect(SORT_OPTIONS.slice(1)).toEqual([...SORTS]);
    expect(SORT_LABEL.default).toBe('Folder order');
  });

  it('clearSort() then loadSort() is null; a saved sort comes back until cleared', () => {
    saveSort('priority');
    expect(loadSort()).toBe('priority');
    clearSort();
    expect(loadSort()).toBeNull();
    expect(localStorage.getItem('vori.backlog.sort')).toBeNull();
  });

  it('clearSort() is harmless when nothing is stored', () => {
    expect(() => clearSort()).not.toThrow();
    expect(loadSort()).toBeNull();
  });

  it('each existing sort orders the fixture as before', () => {
    expect(order('newest')).toBe('dacb');
    expect(order('oldest')).toBe('bcad');
    expect(order('priority')).toBe('dbca');
    expect(order('due')).toBe('cadb');
    expect(order('title')).toBe('bcad'); // alpha Bravo Charlie delta
  });

  it('does not mutate its input', () => {
    const copy = [...fixture];
    sortRows(fixture, 'title');
    expect(fixture).toEqual(copy);
  });
});
