import { describe, expect, test } from 'vitest';
import type { AgentRecord, WorkProject } from 'vori-types';
import { searchBrowser, searchConversation, searchMachine, searchProjects, searchTasks, PER_SOURCE_CAP } from './browserSources';
import { isSearchHit, makeSnippet, matchesAll, parseTerms, SNIPPET_CHARS } from './match';
import parity from './parity.fixture.json';

const project = (over: Partial<WorkProject>): WorkProject => ({
  slug: 'p', name: 'P', product: '', status: 'active', problem: '', stage: 'design', stage_label: 'Design',
  stages: {} as WorkProject['stages'], tasks: { open: 0, done: 0, board_open: 0, rows: [] },
  learned: {} as WorkProject['learned'], updated_at: 0, ...over,
});
const agent = (over: Partial<AgentRecord>): AgentRecord => ({ label: 'l', status: 'running', task: '', result: '', ...over } as AgentRecord);

describe('parity with vori/search.py', () => {
  // the fixture is written by the Python half; if either side's parsing or snippet cut changes, this goes red
  test.each(parity.map((c) => [c.text, c] as const))('%s', (_n, c) => {
    expect(parseTerms(c.text)).toEqual(c.terms);
    expect(c.terms.length > 0 && matchesAll(c.terms, ...c.texts)).toBe(c.matches);
    if (c.terms.length) {
      const got = makeSnippet(c.texts, c.terms);
      expect(got.snippet).toBe(c.snippet);
      expect(got.spans).toEqual(c.spans);
    }
  });
});

describe('browser sources', () => {
  test('conversation: only what was said, newest first, marked with a ref the server hit can be deduped by', () => {
    const g = searchConversation(['billing'], {
      id: 'conv_a',
      lines: [
        { kind: 'you', text: 'the billing thing', seq: 4 },
        { kind: 'rule', text: '───billing───' },
        { kind: 'claude', text: '  billing is half done' },
      ],
    });
    expect(g.scope).toBe('conversation');
    expect(g.total).toBe(2);
    expect(g.hits.map((h) => h.title)).toEqual(['Ginu', 'you']);
    expect(g.hits[1].ref).toBe('conv_a:4');
    expect(g.hits[0].ref).toBe('live:2');
    expect(g.hits[1].jump).toEqual({ route: '/', params: { view: 'conversation', text: 'the billing thing' } });
  });

  test('machine feed: rows by text, jump locates the row by its text', () => {
    const g = searchMachine(['finished'], [
      { kind: 'tool', text: '✔ [a] finished' }, { kind: 'tool', text: '⟩ Read · x' },
    ]);
    expect(g.total).toBe(1);
    expect(g.hits[0].jump.params).toEqual({ view: 'feed', text: '✔ [a] finished' });
  });

  test('projects: name, problem, product and stage; archived ones are included and marked; task rows too', () => {
    const g = searchProjects(['search'], [
      project({ slug: 'a', name: 'Searchplan', problem: 'Find things' }),
      project({ slug: 'b', name: 'Old', problem: 'a search once', status: 'archived' }),
      project({ slug: 'c', name: 'C', tasks: { open: 1, done: 0, board_open: 0, rows: [{ n: 1, title: 'wire search up', done: false, heading: '', line_from: 1, line_to: 1, board: '' }] } }),
      project({ slug: 'd', name: 'Nope' }),
    ]);
    expect(g.total).toBe(3);
    const byRef = Object.fromEntries(g.hits.map((h) => [h.ref, h]));
    expect(byRef.a.jump.route).toBe('/work/projects/a');
    expect(byRef.b.detail).toContain('archived');
    expect(byRef['c#1'].detail).toContain('task');
  });

  test('tasks: label, title, brief and result; VS Code chat tabs are not tasks', () => {
    const g = searchTasks(['tokens'], {
      one: agent({ label: 'the auth one', title: 'Auth', task: 'Move tokens', run_id: 'auth@1' }),
      two: agent({ label: 'tab', kind: 'ide', task: 'tokens' }),
      three: agent({ label: 'x', task: 'unrelated' }),
    });
    expect(g.total).toBe(1);
    expect(g.hits[0]).toMatchObject({ ref: 'auth@1', title: 'Auth', jump: { route: '/tasks', params: { task: 'the auth one' } } });
  });

  test('every hit has the server hit shape, spans land on the terms, snippets fit', () => {
    const long = `${'pad '.repeat(80)}needle${' tail'.repeat(80)}`;
    const groups = searchBrowser('needle', {
      machine: [{ kind: 'tool', text: long }],
      conversation: { lines: [{ kind: 'claude', text: long }] },
      projects: [project({ problem: long })],
      agents: { a: agent({ task: long }) },
    });
    expect(groups.map((g) => g.scope)).toEqual(['conversation', 'machine', 'projects', 'tasks']);
    for (const g of groups) for (const h of g.hits) {
      expect(isSearchHit(h)).toBe(true);
      expect(h.snippet.length).toBeLessThanOrEqual(SNIPPET_CHARS);
      for (const [s, e] of h.spans) expect(h.snippet.slice(s, e).toLowerCase()).toBe('needle');
    }
  });

  test('a cap keeps the true total', () => {
    const lines = Array.from({ length: 30 }, (_, i) => ({ kind: 'you', text: `billing ${i}` }));
    const g = searchConversation(['billing'], { lines });
    expect(g.total).toBe(30);
    expect(g.hits).toHaveLength(PER_SOURCE_CAP);
  });

  test('no terms (empty or one character) searches nothing', () => {
    const input = { machine: [], conversation: { lines: [{ kind: 'you', text: 'aaa' }] }, projects: [], agents: {} };
    expect(searchBrowser('', input)).toEqual([]);
    expect(searchBrowser('a', input)).toEqual([]);
  });
});
