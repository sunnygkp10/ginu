/**
 * The query cache (memory spec §9.4): Zustand holds pushed slices,
 * TanStack Query holds fetched detail — two stores, two jobs; nothing
 * lives in both.
 *
 * The fetcher IS the socket (`connection.query`); keys are [name, params].
 * Retry only on `unavailable` (dropped socket) or `timeout` (no reply came
 * back at all — `connection.ts`'s own default deadline) — a not_found or
 * invalid re-asks the same wrong question. Invalidation is driven by
 * patches: a slice patch maps to the query families it makes stale.
 */

import { QueryClient, useQuery } from '@tanstack/react-query';
import { QueryError, connection } from './connection';
import { useLive } from '../store/live';
import { useWiredStore } from '../store/wired';

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: (failureCount, error) =>
        error instanceof QueryError &&
        (error.code === 'unavailable' || error.code === 'timeout') &&
        failureCount < 5,
      retryDelay: (attempt) => Math.min(500 * 2 ** attempt, 8000),
      staleTime: 30_000,
    },
  },
});

/** Slice → the query families its patches make stale. The server's
 *  memory_meta patch fires on every vault write and dreamer transition,
 *  so it stands in for per-path `touched` lists until the relay carries
 *  them. */
const PATCH_INVALIDATES: Record<string, string[]> = {
  memory_meta: ['memory.', 'dreamer.', 'vault.'],
  review: ['vault.', 'work.'],
  // the projects slice is pushed on every vault write under the two work
  // scopes, so it stands in for per-path touched lists there too
  projects: ['work.', 'vault.'],
  // the definitions slice is rewritten on any extensions vault write, so
  // every ext.* query goes stale with it
  extensions: ['ext.'],
  // a trigger fire republishes ext_activity (never extensions, decision
  // §2.9's whole point) — its own run just landed a new file `ext.runs`/
  // `ext.run` (task 38) haven't seen yet, so treat it the same way
  ext_activity: ['ext.'],
  // the account slice is pushed when a sign-in resolves in the browser or a
  // reachability probe changes its reading — the two things `staleTime`
  // cannot cover, because a query that is not yet stale is never refetched
  // on focus, and the row is on screen the whole time
  account: ['account.'],
  // the avatar slice never carries the photo itself (schema.py's
  // AvatarSlice docstring) — only "the choice moved," so a preset switch
  // or a new custom photo invalidates the query that actually holds it
  avatar: ['avatar.'],
  // the always-on projections move whenever a task starts, finishes or asks
  // for something — the paged board (`tasks.page`) refetches with them
  agents_live: ['tasks.'],
  agents_news: ['tasks.'],
};

export function invalidateForPatch(slice: string): void {
  const prefixes = PATCH_INVALIDATES[slice];
  if (!prefixes) return;
  invalidateFamily(...prefixes);
}

/** Mark every cached query whose name starts with one of `prefixes` stale. */
export function invalidateFamily(...prefixes: string[]): void {
  queryClient.invalidateQueries({
    predicate: (q) =>
      prefixes.some((p) => String(q.queryKey[0] ?? '').startsWith(p)),
  });
}

/** A server query as a hook: enabled only while live and the server lists
 *  the name in hello.queries (the wired-registry rule). */
export function useServerQuery<T = unknown>(
  name: string, params: Record<string, unknown> = {},
  opts: { enabled?: boolean; staleTime?: number } = {},
) {
  const live = useLive((s) => s.conn === 'live');
  const served = useWiredStore((s) => s.queries?.has(name) ?? false);
  return useQuery<T>({
    queryKey: [name, params],
    queryFn: () => connection.query<T>(name, params),
    enabled: live && served && (opts.enabled ?? true),
    ...(opts.staleTime !== undefined ? { staleTime: opts.staleTime } : {}),
  }, queryClient);
}
