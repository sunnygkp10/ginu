/**
 * The shape global search speaks, on both sides of the door (search design
 * §3). `search.global` answers in it, and the browser-owned sources (machine
 * feed, loaded conversation, projects, live tasks) produce the very same hit,
 * so the dialog renders one thing whatever the source.
 */

/** Where a hit goes: a route plus params the frontend resolves — never a free-form URL. */
export interface SearchJump {
  route: string;
  params: Record<string, string>;
}

export interface SearchHit {
  /** Stable id within its scope: a note id, `slug/stage`, `conv:seq`, a run id, a feed row key. */
  ref: string;
  title: string;
  /** At most ~160 chars of context around the first match. */
  snippet: string;
  /** `[start, end)` offsets into `snippet`, one per occurrence of a term. */
  spans: [number, number][];
  /** ISO time or epoch seconds, as the source has it; display only. */
  at?: string;
  /** A short label beside the title: a note's scope, a stage file, a task's status. */
  detail?: string;
  jump: SearchJump;
}

/** Sources the server answers. The rest are searched in the page. */
export type ServerScope = 'conversation_history' | 'stage_files' | 'task_history' | 'memory';
export type BrowserScope = 'conversation' | 'machine' | 'projects' | 'tasks';
export type SearchScope = ServerScope | BrowserScope;

export interface SearchGroup {
  scope: SearchScope;
  /** The true count, which may exceed `hits.length` (the per-source cap). */
  total: number;
  /** The server stopped at its time budget; there may be more. */
  truncated: boolean;
  hits: SearchHit[];
  /** This group failed and says why; the others are unaffected. */
  error?: string;
}

export interface SearchResult {
  groups: SearchGroup[];
}

/** Under this the field is noise, and nothing is asked of anyone. */
export const MIN_SEARCH_CHARS = 2;
export const SEARCH_DEBOUNCE_MS = 200;
/** What the dialog shows when this server has no `search.global`. */
export const OLD_SERVER_NOTICE = 'older server — memory and files not searchable';
