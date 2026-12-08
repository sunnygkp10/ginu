import { describe, expect, test } from 'vitest';
import { flatRows, jumpUrl, mergeSections, SECTION_CAP, whenLabel } from './results';
import type { SearchGroup, SearchHit } from './types';

const hit = (ref: string, over: Partial<SearchHit> = {}): SearchHit => ({
  ref, title: ref, snippet: ref, spans: [], jump: { route: '/', params: {} }, ...over,
});
const group = (scope: SearchGroup['scope'], hits: SearchHit[], over: Partial<SearchGroup> = {}): SearchGroup => ({
  scope, total: hits.length, truncated: false, hits, ...over,
});
const ALL = ['conversation_history', 'stage_files', 'task_history', 'memory'] as const;
const base = { serverPending: false, serverError: null, serverScopes: [...ALL] };

describe('mergeSections', () => {
  test('sections come in the fixed order whatever order the groups arrive in', () => {
    const s = mergeSections({
      ...base,
      browser: [group('tasks', [hit('t')]), group('machine', [hit('m')]), group('conversation', [hit('c')])],
      server: [group('memory', [hit('n')]), group('stage_files', [hit('s')])],
    });
    expect(s.map((x) => x.def.key)).toEqual(['conversation', 'machine', 'projects', 'tasks', 'memory']);
  });

  test('a server hit the page already shows is dropped and not counted twice', () => {
    const s = mergeSections({
      ...base,
      browser: [group('conversation', [hit('conv_a:4')])],
      server: [group('conversation_history', [hit('conv_a:4'), hit('conv_a:1')])],
    });
    expect(s[0].hits.map((h) => h.ref)).toEqual(['conv_a:4', 'conv_a:1']);
    expect(s[0].total).toBe(2);
  });

  test('page-owned hits lead their section, server hits follow', () => {
    const s = mergeSections({ ...base, browser: [group('projects', [hit('p')])], server: [group('stage_files', [hit('p/design')])] });
    expect(s[0].hits.map((h) => h.ref)).toEqual(['p', 'p/design']);
  });

  test('a capped section keeps the true total and offers show-all after its hits', () => {
    const many = Array.from({ length: 30 }, (_, i) => hit(`n${i}`));
    const s = mergeSections({ ...base, browser: [], server: [group('memory', many.slice(0, 20), { total: 87 })] });
    expect(s[0]).toMatchObject({ total: 87 });
    expect(s[0].hits).toHaveLength(SECTION_CAP);
    const rows = flatRows(s);
    expect(rows).toHaveLength(21);
    expect(rows[20]).toMatchObject({ type: 'all', label: 'show all 87 in memory', jump: { route: '/memory' } });
  });

  test('a failed server group says which one failed and keeps its siblings', () => {
    const s = mergeSections({
      ...base, browser: [],
      server: [group('memory', [], { error: 'index is rebuilding' }), group('conversation_history', [hit('x')])],
    });
    const mem = s.find((x) => x.def.key === 'memory')!;
    expect(mem.errors).toEqual(['memory: index is rebuilding']);
    expect(s.find((x) => x.def.key === 'conversation')!.hits).toHaveLength(1);
  });

  test('while the server has not answered, its sections are loading; page hits are already there', () => {
    const s = mergeSections({ ...base, serverPending: true, browser: [group('machine', [hit('m')])], server: [] });
    expect(s.find((x) => x.def.key === 'machine')!.loading).toBe(false);
    expect(s.find((x) => x.def.key === 'memory')!.loading).toBe(true);
    expect(s.find((x) => x.def.key === 'memory')!.hits).toEqual([]);
  });

  test('a whole-request failure names each server source, and no section is stuck loading', () => {
    const s = mergeSections({ ...base, serverError: 'socket closed', browser: [], server: [] });
    expect(s.every((x) => !x.loading)).toBe(true);
    expect(s.find((x) => x.def.key === 'memory')!.errors[0]).toBe('memory: socket closed');
  });

  test('on an old server nothing server-side is awaited or reported', () => {
    expect(mergeSections({ ...base, serverScopes: [], serverPending: true, browser: [group('machine', [hit('m')])], server: [] }))
      .toHaveLength(1);
  });

  test('nothing anywhere is an empty list', () => {
    expect(mergeSections({ ...base, browser: [], server: [] })).toEqual([]);
  });
});

describe('flatRows and helpers', () => {
  test('headings are not rows and ids are unique', () => {
    const rows = flatRows(mergeSections({ ...base, browser: [group('machine', [hit('a'), hit('b')])], server: [group('memory', [hit('c')])] }));
    expect(rows.map((r) => r.type)).toEqual(['hit', 'hit', 'hit']);
    expect(new Set(rows.map((r) => r.id)).size).toBe(3);
  });
  test('jumpUrl builds a query string, or none', () => {
    expect(jumpUrl({ route: '/memory', params: { tab: 'sessions', seq: '3' } })).toBe('/memory?tab=sessions&seq=3');
    expect(jumpUrl({ route: '/work/projects/a', params: {} })).toBe('/work/projects/a');
  });
  test('whenLabel reads ISO text and epoch seconds, and shrugs at nonsense', () => {
    const now = Date.parse('2026-10-02T12:00:00Z');
    expect(whenLabel('', now)).toBe('');
    expect(whenLabel('nope', now)).toBe('');
    expect(whenLabel(String(now / 1000 - 60), now)).not.toBe('');
    expect(whenLabel('2026-09-20T09:00:00Z', now)).toMatch(/Sep/);
  });
});
