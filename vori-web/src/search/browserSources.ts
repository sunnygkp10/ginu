/**
 * The sources global search reads in the page (search design §3): the machine
 * feed, the live conversation, projects and tasks. Pure functions over the
 * slices, returning the same hit shape the server does, so the dialog renders
 * one thing. Nothing here touches the network.
 *
 * Loaded history pages are component state in the conversation panel, not a
 * slice, so they are not read here; the server's `conversation_history` scope
 * covers them (they are the same log), and the dialog drops a server hit that
 * a live hit already shows, by `ref`.
 */
import type { AgentRecord, ConversationLine, MachineChannelLine, WorkProject } from 'vori-types';
import { makeSnippet, matchesAll, parseTerms } from './match';
import type { SearchGroup, SearchHit, SearchScope } from './types';
import { BRAND } from '../brand';

export const PER_SOURCE_CAP = 20;

export interface BrowserInput {
  machine: MachineChannelLine[];
  conversation: { id?: string; lines: ConversationLine[] };
  projects: WorkProject[];
  agents: Record<string, AgentRecord>;
}

/** What the page locates by text when a jump lands (a row has no id in the DOM). */
const locator = (text: string) => text.replace(/\s+/g, ' ').trim().slice(0, 80);

function group(scope: SearchScope, found: (() => SearchHit)[]): SearchGroup {
  return {
    scope,
    total: found.length,
    truncated: false,
    hits: found.slice(0, PER_SOURCE_CAP).map((make) => make()),
  };
}

/** Lines worth finding: what was said, not the dividers and rules. */
const SAID = new Set(['you', 'claude']);

export function searchConversation(terms: string[], c: BrowserInput['conversation']): SearchGroup {
  const found: (() => SearchHit)[] = [];
  for (let i = c.lines.length - 1; i >= 0; i--) {
    const line = c.lines[i];
    if (!SAID.has(line.kind) || !matchesAll(terms, line.text)) continue;
    found.push(() => {
      const { snippet, spans } = makeSnippet([line.text], terms);
      return {
        ref: line.seq !== undefined && c.id ? `${c.id}:${line.seq}` : `live:${i}`,
        title: line.kind === 'you' ? 'you' : BRAND.name,
        snippet, spans,
        at: line.at !== undefined ? String(line.at) : undefined,
        jump: { route: '/', params: { view: 'conversation', text: locator(line.text) } },
      };
    });
  }
  return group('conversation', found);
}

export function searchMachine(terms: string[], lines: MachineChannelLine[]): SearchGroup {
  const found: (() => SearchHit)[] = [];
  for (let i = lines.length - 1; i >= 0; i--) {
    const line = lines[i];
    if (!matchesAll(terms, line.text)) continue;
    found.push(() => {
      const { snippet, spans } = makeSnippet([line.text], terms);
      return {
        ref: `${line.kind}|${line.text.slice(0, 80)}|${i}`,
        title: 'machine feed', snippet, spans,
        jump: { route: '/', params: { view: 'feed', text: locator(line.text) } },
      };
    });
  }
  return group('machine', found);
}

export function searchProjects(terms: string[], projects: WorkProject[]): SearchGroup {
  const found: (() => SearchHit)[] = [];
  for (const p of projects) {
    const marked = p.status && p.status !== 'active' ? p.status : '';
    const route = `/work/projects/${p.slug}`;
    if (matchesAll(terms, p.name, p.problem, p.product, p.stage_label)) {
      found.push(() => {
        const { snippet, spans } = makeSnippet([p.problem, p.name, p.product, p.stage_label], terms);
        return {
          ref: p.slug, title: p.name, snippet, spans,
          at: p.updated_at ? String(p.updated_at) : undefined,
          detail: [p.stage_label, marked].filter(Boolean).join(' · '),
          jump: { route, params: {} },
        };
      });
    }
    for (const row of p.tasks?.rows ?? []) {
      if (!matchesAll(terms, row.title)) continue;
      found.push(() => {
        const { snippet, spans } = makeSnippet([row.title], terms);
        return {
          ref: `${p.slug}#${row.task_line_id ?? row.n}`, title: p.name, snippet, spans,
          detail: ['task', row.done ? 'done' : '', marked].filter(Boolean).join(' · '),
          jump: { route, params: {} },
        };
      });
    }
  }
  return group('projects', found);
}

export function searchTasks(terms: string[], agents: Record<string, AgentRecord>): SearchGroup {
  const found: (() => SearchHit)[] = [];
  const records = Object.values(agents)
    .filter((a) => a.kind !== 'ide')
    .sort((a, b) => (b.queued_at ?? 0) - (a.queued_at ?? 0));
  for (const a of records) {
    if (!matchesAll(terms, a.label, a.title ?? '', a.task ?? '', a.result ?? '')) continue;
    found.push(() => {
      const { snippet, spans } = makeSnippet([a.task ?? '', a.result ?? '', a.title ?? '', a.label], terms);
      return {
        ref: a.run_id || a.label, title: a.title || a.label, snippet, spans,
        detail: String(a.status ?? ''),
        jump: { route: '/tasks', params: { task: a.label } },
      };
    });
  }
  return group('tasks', found);
}

/** Every browser-owned group that has hits, in the dialog's order. Empty for no terms. */
export function searchBrowser(text: string, input: BrowserInput): SearchGroup[] {
  const terms = parseTerms(text);
  if (!terms.length) return [];
  return [
    searchConversation(terms, input.conversation),
    searchMachine(terms, input.machine),
    searchProjects(terms, input.projects),
    searchTasks(terms, input.agents),
  ].filter((g) => g.total > 0);
}
