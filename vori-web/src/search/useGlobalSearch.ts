import { useEffect, useState } from 'react';
import { useServerQuery } from '../connection/query';
import { useWired } from '../store/wired';
import { MIN_SEARCH_CHARS, SEARCH_DEBOUNCE_MS, type SearchGroup, type SearchResult, type ServerScope } from './types';

/** `value`, but only once it has held still for `ms`. */
export function useDebounced<T>(value: T, ms: number): T {
  const [out, setOut] = useState(value);
  useEffect(() => {
    if (ms <= 0) { setOut(value); return undefined; }
    const t = setTimeout(() => setOut(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return out;
}

export interface GlobalSearch {
  /** This server lists `search.global`; false on an old backend, or before hello. */
  served: boolean;
  /** A hello has arrived and still the server lacks it: say so, quietly. */
  oldServer: boolean;
  groups: SearchGroup[];
  /** A request for THIS text is in flight, or the text has not settled yet. */
  pending: boolean;
  /** The whole request failed (the socket, a timeout) — distinct from one group's own `error`. */
  error: string | null;
}

/**
 * The server half of global search (search design §3, §7 of the task list).
 * The text is debounced and carried in the query key, so a newer keystroke
 * supersedes the one in flight: an answer for earlier text lands under its own
 * key and is never shown. Below two characters nothing is asked. On a server
 * without `search.global` no request is made at all — the caller still has the
 * browser-owned sources, and `oldServer` tells it to say what is missing.
 *
 * `staleTime: 0`: a search is a question about the present. Reopening the
 * dialog, or reconnecting, asks again rather than replaying a 30 s old answer.
 */
export function useGlobalSearch(text: string, scopes?: ServerScope[]): GlobalSearch {
  const wired = useWired({ queries: ['search.global'] });
  const typed = text.trim();
  const settled = useDebounced(typed, SEARCH_DEBOUNCE_MS);
  const active = settled.length >= MIN_SEARCH_CHARS;
  const q = useServerQuery<SearchResult>(
    'search.global',
    scopes ? { text: settled, scopes } : { text: settled },
    { enabled: active, staleTime: 0 },
  );
  const asking = active && wired.wired;
  return {
    served: wired.wired,
    oldServer: wired.ready && !wired.wired,
    groups: asking && !q.isError ? q.data?.groups ?? [] : [],
    pending: wired.wired && typed.length >= MIN_SEARCH_CHARS && (settled !== typed || q.isFetching),
    error: asking && q.isError ? (q.error as Error | null)?.message ?? 'the search failed' : null,
  };
}
