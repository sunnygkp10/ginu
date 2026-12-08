/**
 * The wired registry (frontend-arch §5.2): what THIS server serves, learned
 * from `hello`. Screens declare needs via `useWired`; anything missing
 * renders `<NotWired>` or a disabled control. No hardcoded coming-soon flags.
 */

import { create } from 'zustand';
import type { ServerInfo } from 'vori-types';

interface WiredState {
  ready: boolean;           // a hello has been applied
  slices: ReadonlySet<string>;
  acts: ReadonlySet<string> | null;   // null = old server, no capability list
  streams: ReadonlySet<string>;
  /** query names (memory spec §9.2); null = old server, serves none */
  queries: ReadonlySet<string> | null;
  server: ServerInfo | null;          // version/commit/machine, when served
  /** `hello.features` (on-demand remote §6); empty from an older server */
  features: ReadonlySet<string>;
  setFromHello: (
    root: Record<string, number>,
    acts?: string[],
    streams?: string[],
    server?: ServerInfo,
    queries?: string[],
    features?: string[],
  ) => void;
  /** A `caps` frame (windows sign-in diagnosis): acts/queries a surface
   *  wired in after this page's `hello` already went out. Always a union
   *  with what's held — `attach_registry` only ever adds doors, never
   *  removes one, so a later list is never a reason to drop an act a
   *  fresher hello would still show. */
  mergeCaps: (acts?: string[], queries?: string[]) => void;
}

export const useWiredStore = create<WiredState>((set) => ({
  ready: false,
  slices: new Set<string>(),
  acts: null,
  streams: new Set<string>(),
  queries: null,
  server: null,
  features: new Set<string>(),
  setFromHello: (root, acts, streams, server, queries, features) =>
    set((prev) => ({
      ready: true,
      slices: new Set([...prev.slices, ...Object.keys(root)]),
      // An old server sends no capability lists
      // the client then treats every act vori-types knows as available.
      // Queries are the opposite: absent means the server has none.
      acts: acts ? new Set(acts) : null,
      streams: streams ? new Set(streams) : prev.streams,
      queries: queries ? new Set(queries) : prev.queries,
      server: server ?? prev.server,
      // a fresh hello is the whole truth about this server's features
      features: new Set(features ?? []),
    })),
  mergeCaps: (acts, queries) =>
    set((prev) => ({
      acts: acts ? new Set([...(prev.acts ?? []), ...acts]) : prev.acts,
      queries: queries
        ? new Set([...(prev.queries ?? []), ...queries])
        : prev.queries,
    })),
}));

export interface WiredNeed {
  slices?: string[];
  acts?: string[];
  queries?: string[];
}

export interface WiredResult {
  ready: boolean;
  wired: boolean;
  missing: string[];
}

export function useWired(need: WiredNeed): WiredResult {
  const { ready, slices, acts, queries } = useWiredStore();
  const missing: string[] = [];
  for (const s of need.slices ?? []) {
    if (!slices.has(s)) missing.push(`slice:${s}`);
  }
  if (acts !== null) {
    for (const a of need.acts ?? []) {
      if (!acts.has(a)) missing.push(`act:${a}`);
    }
  }
  for (const q of need.queries ?? []) {
    if (!queries?.has(q)) missing.push(`query:${q}`);
  }
  return { ready, wired: ready && missing.length === 0, missing };
}
