/**
 * `useAgentTerm(label, prio)` — an agent's terminal lines (design §3.2).
 *
 * Mounting is what subscribes: the label goes into `useTermStore.interest`
 * (the `want` frame's tails) and a snapshot is fetched with `agent.tail`.
 * Re-mounting within the same run asks only for what was missed. A prefetch
 * mount (`prio: 'prefetch'`) draws nothing — it only keeps a neighbour's
 * lines current so a swipe onto it has no loader.
 *
 * Against a backend that does not serve `agent.tail` — or for a pane with
 * `prio: null` — there is no store to stitch: the lines are the record's last few plus whatever streamed in
 * on this page, which is what the panel did before.
 */

import { useCallback, useEffect, useRef } from 'react';
import { connection } from '../connection/connection';
import { useLive } from './live';
import { useWiredStore } from './wired';
import {
  termBeginFetch, termApplyReply, termEnsure, termFailFetch, termLoadEarlier,
  termRegister, termRequestSync, useTermStore, type TermReply,
} from './agentTerm';

const NO_LINES: string[] = [];

export interface AgentTerm {
  lines: string[];
  /** lines dropped off the front, and a replace counter — for `Term` */
  offset: number;
  epoch: number;
  /** a first fetch with nothing to show yet: cover the terminal */
  loading: boolean;
  /** lines are showing and a fetch is bringing them up to date: a thin bar */
  updating: boolean;
  /** older lines exist than are held */
  truncated: boolean;
  /** the last fetch failed; `refresh` retries it */
  error: string | null;
  /** the backend does not serve `agent.tail`: lines are the old seed merge */
  fallback: boolean;
  refresh: () => void;
  loadEarlier: () => void;
}

export function useAgentTerm(
  label: string, prio: 'focus' | 'prefetch' | null = 'focus', seed: string[] = NO_LINES,
): AgentTerm {
  // `prio: null` is a pane nobody is looking at or about to: no
  // subscription, no fetch — the record's own tail and whatever streams in
  const queried = useWiredStore((s) => s.ready && (s.queries?.has('agent.tail') ?? false));
  const served = queried && prio !== null;
  const live = useLive((s) => s.conn === 'live');
  const entry = useTermStore((s) => s.entries[label]);
  const streamTail = useLive((s) => s.tails[label] ?? NO_LINES);

  // rec.tail and the stream come off the same publisher. Once a live line
  // has arrived rec.tail's growth IS those lines, so it is captured once,
  // before that, and frozen — reading it live too would write lines twice.
  const seedRef = useRef<string[]>(seed);
  if (streamTail.length === 0) seedRef.current = seed;

  useEffect(() => {
    if (!served) return;
    termEnsure(label);
    const release = termRegister(label, prio!);
    return release;
  }, [served, label, prio]);

  // on mount, and each time the link comes back: bring the entry up to date
  useEffect(() => {
    if (served && live) termRequestSync(label);
  }, [served, live, label]);

  const wanted = entry?.want ?? null;
  const fetching = entry?.fetching ?? false;
  useEffect(() => {
    if (!served || !live || !wanted || fetching) return;
    const ask = termBeginFetch(label);
    if (!ask) return;
    const params: Record<string, unknown> = { label, max_bytes: ask.maxBytes };
    if (ask.since !== undefined) { params.since = ask.since; params.run = ask.run; }
    connection.query<TermReply>('agent.tail', params).then(
      (reply) => termApplyReply(label, ask, reply),
      (err) => termFailFetch(label, (err as { code?: string })?.code ?? String(err)),
    );
  }, [served, live, wanted, fetching, label]);

  const refresh = useCallback(() => termRequestSync(label), [label]);
  const loadEarlier = useCallback(() => termLoadEarlier(label), [label]);

  if (!served) {
    return {
      lines: [...seedRef.current, ...streamTail].slice(-300), offset: 0, epoch: 0, loading: false, updating: false,
      truncated: false, error: null, fallback: true, refresh, loadEarlier,
    };
  }
  const held = entry !== undefined && entry.run !== null;
  const busy = entry === undefined || entry.fetching || entry.want !== null;
  return {
    // a held run shows its lines; before that, the record's own tail rather than a blank
    lines: held ? entry.lines : (entry?.error ? seedRef.current : NO_LINES),
    offset: held ? entry.dropped : 0,
    epoch: held ? entry.epoch : 0,
    loading: !held && busy && !entry?.error,
    updating: held && busy,
    truncated: entry?.truncated ?? false,
    error: entry?.error ?? null,
    fallback: false, refresh, loadEarlier,
  };
}
