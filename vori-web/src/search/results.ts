/**
 * Turning the two halves of a global search — what the page found and what
 * the server found — into the one list the dialog shows (search design §4.4):
 * fixed section order, one hit shape, a server hit dropped when the page
 * already shows the same thing, and a flat row list for the keyboard.
 */
import type { SearchGroup, SearchHit, SearchJump, SearchScope } from './types';

/** How many rows a section shows before "show all". */
export const SECTION_CAP = 20;

export interface SectionDef {
  key: string;
  label: string;
  /** the page-owned scope(s) first, then the server's; hits keep that order */
  scopes: SearchScope[];
  /** where "show all" goes: that source's own screen */
  all: SearchJump;
}

/** Fixed: conversation · machine feed · projects · tasks · memory. */
export const SECTIONS: SectionDef[] = [
  { key: 'conversation', label: 'conversation', scopes: ['conversation', 'conversation_history'], all: { route: '/memory', params: { tab: 'sessions' } } },
  { key: 'machine', label: 'machine feed', scopes: ['machine'], all: { route: '/', params: {} } },
  { key: 'projects', label: 'projects', scopes: ['projects', 'stage_files'], all: { route: '/work', params: {} } },
  { key: 'tasks', label: 'tasks', scopes: ['tasks', 'task_history'], all: { route: '/tasks', params: { tab: 'history' } } },
  { key: 'memory', label: 'memory', scopes: ['memory'], all: { route: '/memory', params: {} } },
];

export interface Section {
  def: SectionDef;
  total: number;
  hits: SearchHit[];
  /** the server stopped at its time budget for something in this section */
  truncated: boolean;
  /** a server source in this section failed, and why — the rest of the section is still good */
  errors: string[];
  /** a server source in this section has not answered yet */
  loading: boolean;
}

export interface MergeInput {
  browser: SearchGroup[];
  server: SearchGroup[];
  /** a server request for the current text is in flight */
  serverPending: boolean;
  /** the whole server request failed */
  serverError: string | null;
  /** server scopes this server can be asked about (all four on a current one) */
  serverScopes: SearchScope[];
}

export function mergeSections({ browser, server, serverPending, serverError, serverScopes }: MergeInput): Section[] {
  const byScope = new Map<SearchScope, SearchGroup>();
  for (const g of [...browser, ...server]) byScope.set(g.scope, g);
  const out: Section[] = [];
  for (const def of SECTIONS) {
    const seen = new Set<string>();
    const hits: SearchHit[] = [];
    let total = 0;
    let truncated = false;
    const errors: string[] = [];
    let loading = false;
    for (const scope of def.scopes) {
      const g = byScope.get(scope);
      const isServer = serverScopes.includes(scope);
      if (isServer && !g) {
        if (serverError) errors.push(`${scopeName(scope)}: ${serverError}`);
        else if (serverPending) loading = true;
      }
      if (!g) continue;
      if (g.error) errors.push(`${scopeName(scope)}: ${g.error}`);
      truncated ||= g.truncated;
      total += g.total;
      for (const h of g.hits) {
        // the same turn or task shown by the page and answered by the server
        if (seen.has(h.ref)) { total -= 1; continue; }
        seen.add(h.ref);
        hits.push(h);
      }
    }
    if (hits.length || errors.length || loading) {
      out.push({ def, total: Math.max(total, hits.length), hits: hits.slice(0, SECTION_CAP), truncated, errors, loading });
    }
  }
  return out;
}

const SCOPE_NAMES: Record<string, string> = {
  conversation_history: 'older conversations', stage_files: 'stage files', task_history: 'task history', memory: 'memory',
};
function scopeName(scope: SearchScope): string {
  return SCOPE_NAMES[scope] ?? scope;
}

export type Row =
  | { type: 'hit'; id: string; section: string; hit: SearchHit }
  | { type: 'all'; id: string; section: string; label: string; jump: SearchJump };

/** What the arrow keys walk: every hit, and a "show all" row after a capped section. Headings are not rows. */
export function flatRows(sections: Section[]): Row[] {
  const rows: Row[] = [];
  sections.forEach((s) => {
    s.hits.forEach((hit, i) => rows.push({ type: 'hit', id: `search-opt-${s.def.key}-${i}`, section: s.def.key, hit }));
    if (s.total > s.hits.length) {
      rows.push({ type: 'all', id: `search-opt-${s.def.key}-all`, section: s.def.key, label: `show all ${s.total} in ${s.def.label}`, jump: s.def.all });
    }
  });
  return rows;
}

/** `/memory` + `{tab: 'sessions'}` → `/memory?tab=sessions`. */
export function jumpUrl(j: SearchJump): string {
  const q = new URLSearchParams(j.params).toString();
  return q ? `${j.route}?${q}` : j.route;
}

/** A hit's time as a short label; the source gives ISO text or epoch seconds. */
export function whenLabel(at: string | undefined, now: number = Date.now()): string {
  if (!at) return '';
  const ms = /^\d+(\.\d+)?$/.test(at) ? Number(at) * 1000 : Date.parse(at);
  if (!Number.isFinite(ms)) return '';
  const d = new Date(ms);
  return now - ms < 86_400_000
    ? d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
    : d.toLocaleDateString([], { month: 'short', day: 'numeric' });
}
