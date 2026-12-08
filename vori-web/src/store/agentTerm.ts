/**
 * The agent terminal's line store (on-demand remote design §3.2).
 *
 * Per label it keeps `{run, lastSeq, lines}` and stitches a snapshot (the
 * `agent.tail` reply) to the live `tail` frames by `seq`, so a panel opened
 * on a ten-minute-old agent shows its history instead of the last three
 * lines, and a dropped line is noticed and filled rather than silently lost.
 *
 * This module is state transitions only. It does not import the connection
 * (the connection imports it, to feed frames in); `useAgentTerm` is what
 * asks the server. An entry says what it needs next in `want`, and whoever
 * is mounted acts on it.
 *
 *   - a frame whose `seq` is the next one is appended;
 *   - a frame at or below `lastSeq` is a duplicate and dropped;
 *   - a frame past `lastSeq + 1` is held and a gap fill is wanted — nothing
 *     is rendered past the gap, so lines stay contiguous;
 *   - a frame of another `run` is a respawn: a fresh snapshot is wanted;
 *   - frames that arrive while a reply is in flight are held, then applied
 *     if they are newer than the reply.
 *
 * Frames without `seq` (an older backend) are appended with no tracking.
 */

import { create } from 'zustand';

/** a tail frame as the stream carries it; `run`/`seq` are absent from an older backend */
export interface TailFrame { line: string; run?: string; seq?: number }

export type TermWant = 'snapshot' | 'gap' | null;

export interface TermEntry {
  /** the run the lines belong to; null = nothing held (never fetched, or the boot changed) */
  run: string | null;
  lastSeq: number;
  lines: string[];
  /** lines dropped off the front of `lines` by the cap, so a terminal can
   *  tell a sliding window from no news */
  dropped: number;
  /** bumped whenever `lines` is replaced rather than appended to */
  epoch: number;
  /** older lines exist than the snapshot holds (the reply said so) */
  truncated: boolean;
  /** the byte budget the held snapshot was asked for; "load earlier" grows it */
  maxBytes: number;
  pending: TailFrame[];
  fetching: boolean;
  want: TermWant;
  error: string | null;
}

export const TERM_LINE_LIMIT = 2000;
export const TERM_PENDING_LIMIT = 400;
export const TERM_MAX_BYTES = 32768;
/** idle entries kept after their panel closed, most recent first */
const KEEP_IDLE = 12;

export interface TermReply {
  run: string; seq: number; lines: string[]; truncated: boolean;
}
export interface TermAsk { since?: number; run?: string; maxBytes: number }

/** `e` with `more` appended, the front trimmed to the cap */
function append(e: TermEntry, more: string[]): TermEntry {
  const all = [...e.lines, ...more];
  const over = Math.max(0, all.length - TERM_LINE_LIMIT);
  return { ...e, lines: over ? all.slice(over) : all, dropped: e.dropped + over };
}

const blank = (): TermEntry => ({
  run: null, lastSeq: 0, lines: [], dropped: 0, epoch: 0, truncated: false, maxBytes: TERM_MAX_BYTES,
  pending: [], fetching: false, want: null, error: null,
});

type Prio = 'focus' | 'prefetch';

interface TermState {
  entries: Record<string, TermEntry>;
  /** labels with a mounted reader, and the strongest priority among them
   *  (what the `want` frame's `tails` is built from) */
  interest: Record<string, Prio>;
  /** access order, newest last — only to bound how many idle entries stay */
  order: string[];
}

export const useTermStore = create<TermState>(() => ({ entries: {}, interest: {}, order: [] }));

const set = useTermStore.setState;
const get = useTermStore.getState;

function patch(label: string, fn: (e: TermEntry) => TermEntry): void {
  set((s) => {
    const cur = s.entries[label];
    if (!cur) return s;
    return { entries: { ...s.entries, [label]: fn(cur) } };
  });
}

/** append what is in `pending` that follows `e.lastSeq`; a hole asks for a gap fill */
function drain(e: TermEntry): TermEntry {
  if (e.run === null || e.pending.length === 0) return e;
  const mine = e.pending
    .filter((f) => f.run === e.run && f.seq !== undefined && f.seq > e.lastSeq)
    .sort((a, b) => a.seq! - b.seq!);
  let { lastSeq } = e;
  const more: string[] = [];
  let i = 0;
  for (; i < mine.length; i++) {
    const f = mine[i];
    if (f.seq === lastSeq + 1) { more.push(f.line); lastSeq = f.seq; continue; }
    if (f.seq! <= lastSeq) continue;
    break;                                // a hole: the rest wait for the fill
  }
  const rest = mine.slice(i);
  return {
    ...append(e, more), lastSeq, pending: rest,
    want: rest.length && !e.fetching ? 'gap' : e.want,
  };
}

/** make sure an entry exists and note it as recently used */
export function termEnsure(label: string): void {
  set((s) => {
    const order = [...s.order.filter((l) => l !== label), label];
    let entries = s.entries;
    if (!entries[label]) entries = { ...entries, [label]: blank() };
    // bound idle entries; a label with a mounted reader is never dropped
    const idle = order.filter((l) => !s.interest[l]);
    const drop = new Set(idle.slice(0, Math.max(0, idle.length - KEEP_IDLE)));
    if (drop.size) {
      entries = Object.fromEntries(Object.entries(entries).filter(([l]) => !drop.has(l)));
    }
    return { entries, order: order.filter((l) => !drop.has(l)) };
  });
}

/** Ask for the entry to be brought up to date: a snapshot if nothing is
 *  held, otherwise a gap fill from `lastSeq`. A no-op while something is
 *  already in flight or asked for. */
export function termRequestSync(label: string): void {
  patch(label, (e) => {
    if (e.fetching || e.want) return e;
    return { ...e, want: e.run === null ? 'snapshot' : 'gap' };
  });
}

/** "Load earlier lines": a larger snapshot of the same run, replacing the
 *  held lines (the buffer, not the wire, is what bounds how far back). */
export function termLoadEarlier(label: string): void {
  patch(label, (e) => {
    if (e.fetching || !e.truncated) return e;
    return { ...e, maxBytes: e.maxBytes * 4, want: 'snapshot' };
  });
}

/** the connection fed a `tail` stream frame */
export function termOnFrame(label: string, frame: TailFrame): void {
  patch(label, (e) => {
    if (frame.seq === undefined) {
      // an older backend: no sequence to stitch by — append, as the panel always did
      return append(e, [frame.line]);
    }
    const hold = (want: TermWant): TermEntry => ({
      ...e, pending: [...e.pending, frame].slice(-TERM_PENDING_LIMIT),
      want: e.fetching ? e.want : (e.want ?? want),
    });
    if (e.run === null) return { ...e, pending: [...e.pending, frame].slice(-TERM_PENDING_LIMIT) };
    if (frame.run !== e.run) return hold('snapshot');
    if (e.fetching) return hold(null);
    if (frame.seq <= e.lastSeq) return e;
    if (frame.seq === e.lastSeq + 1) {
      return { ...append(e, [frame.line]), lastSeq: frame.seq };
    }
    return hold('gap');
  });
}

/** a request has gone out */
export function termBeginFetch(label: string): TermAsk | null {
  const e = get().entries[label];
  if (!e || e.fetching || !e.want) return null;
  const ask: TermAsk = { maxBytes: e.maxBytes };
  if (e.want === 'gap' && e.run !== null) { ask.since = e.lastSeq; ask.run = e.run; }
  patch(label, (x) => ({ ...x, fetching: true, want: null, error: null }));
  return ask;
}

export function termApplyReply(label: string, ask: TermAsk, reply: TermReply): void {
  patch(label, (e) => {
    const fill = ask.since !== undefined && e.run !== null && reply.run === e.run
      && !reply.truncated && reply.seq >= e.lastSeq;
    const next: TermEntry = fill
      ? { ...append(e, reply.lines), lastSeq: reply.seq }
      : {
        ...e, run: reply.run, lastSeq: reply.seq, lines: reply.lines.slice(-TERM_LINE_LIMIT),
        dropped: 0, epoch: e.epoch + 1, truncated: reply.truncated, maxBytes: ask.maxBytes,
      };
    return drain({ ...next, fetching: false, error: null });
  });
}

export function termFailFetch(label: string, error: string): void {
  patch(label, (e) => ({ ...e, fetching: false, error }));
}

/** a new engine boot: no `seq` from before means anything. The lines stay on
 *  screen until the snapshot replaces them. */
export function termResetBoot(): void {
  set((s) => ({
    entries: Object.fromEntries(Object.entries(s.entries).map(([l, e]) => [l, {
      ...e, run: null, lastSeq: 0, pending: [], want: e.fetching ? e.want : 'snapshot' as const,
    }])),
  }));
}

// -- who is reading -----------------------------------------------------

const counts = new Map<string, { focus: number; prefetch: number }>();

/** a reader mounted; returns its release */
export function termRegister(label: string, prio: Prio): () => void {
  const c = counts.get(label) ?? { focus: 0, prefetch: 0 };
  c[prio]++;
  counts.set(label, c);
  publish(label);
  let released = false;
  return () => {
    if (released) return;
    released = true;
    const cur = counts.get(label);
    if (!cur) return;
    cur[prio]--;
    if (cur.focus + cur.prefetch <= 0) counts.delete(label);
    publish(label);
  };
}

function publish(label: string): void {
  const c = counts.get(label);
  set((s) => {
    const interest = { ...s.interest };
    if (!c) delete interest[label];
    else interest[label] = c.focus > 0 ? 'focus' : 'prefetch';
    return { interest };
  });
}

/** test seam */
export function termReset(): void {
  counts.clear();
  set({ entries: {}, interest: {}, order: [] });
}
