/**
 * What each screen wants pushed (on-demand remote design §2.1, §2.2, §2.3).
 *
 * `SURFACE_WANTS` is the CLIENT's table and the source of truth for
 * interest: it mirrors `vori/remote/priority.py`'s `SURFACE_SLICES` but
 * names only what a surface needs BEYOND the always-on set (session,
 * conversation, attention, permissions, machine_channel, agents_live,
 * agents_news, streams, ext_activity, shells), which the Mac always sends a
 * scoped client. The Python table stays the source of truth for tiers. A
 * stale row here means a screen is missing a slice, which `useWired` and
 * the skeleton make visible rather than silent.
 */

import type { WantSet } from './wantSender';

export const SURFACE_WANTS: Readonly<Record<string, readonly string[]>> = {
  home: [],                    // everything Home draws is always-on; a task popup asks `agent.record`
  agents: [],                  // records from agents_live; tails come from the mounted terminals
  tasks: ['agents'],           // the board needs the backlog (T19 pages it where the server can)
  work: ['projects'],
  memory: ['memory_meta'],
  extensions: ['extensions'],
  shell: [],                   // `shells` is always-on; the pane attaches itself
  settings: ['settings', 'profile', 'updates', 'machine', 'account', 'avatar'],
  gate: [],
  live: ['agents'],
  library: ['projects', 'memory_meta'],
  profile: ['settings', 'account', 'avatar', 'machine', 'updates'],
  attention: [],
  help: [],
};

/** how long a slice or tail stays wanted after its screen is left, so that
 *  "open Tasks, glance, go back, come back" does not pay twice. It lives
 *  here so the server can stay a pure function of the last `want`. */
export const WANT_LINGER_MS = 10_000;

type Prio = 'focus' | 'prefetch';

/** Keeps what left the interest set wanted for a while longer. */
export class WantLinger {
  private until = new Map<string, number>();
  private prio = new Map<string, Prio>();
  private prev = new Set<string>();

  constructor(private now: () => number = () => Date.now(), private ms = WANT_LINGER_MS) {}

  /** `current`: key → priority ('focus' for a slice). Returns every key to
   *  send, and the soonest moment one of the lingering ones expires. */
  apply(current: Map<string, Prio>): { keep: Map<string, Prio>; nextExpiry: number | null } {
    const t = this.now();
    for (const [key, prio] of current) {
      this.until.delete(key);
      this.prio.set(key, prio);
    }
    for (const key of this.prev) {
      if (!current.has(key) && !this.until.has(key)) this.until.set(key, t + this.ms);
    }
    this.prev = new Set(current.keys());
    const keep = new Map(current);
    let next: number | null = null;
    for (const [key, at] of [...this.until]) {
      if (at <= t) { this.until.delete(key); this.prio.delete(key); continue; }
      // one that fell off is no longer what the person is looking at
      keep.set(key, this.prio.get(key) === 'focus' && key.startsWith('slice:') ? 'focus' : 'prefetch');
      next = next === null ? at : Math.min(next, at);
    }
    return { keep, nextExpiry: next };
  }
}

export interface WantInputs {
  surface: string;
  /** mounted terminals: label → priority (`useTermStore.interest`) */
  tails: Readonly<Record<string, Prio>>;
  visible: boolean;
  /** extra slices a screen needs this moment, beyond its table row */
  extra?: readonly string[];
  /** slices a surface does NOT need given what this server serves */
  without?: readonly string[];
}

/** the raw set the screen wants right now (before linger) */
export function wantedKeys(i: WantInputs): Map<string, Prio> {
  const out = new Map<string, Prio>();
  const skip = new Set(i.without ?? []);
  for (const s of [...(SURFACE_WANTS[i.surface] ?? []), ...(i.extra ?? [])]) {
    if (!skip.has(s)) out.set(`slice:${s}`, 'focus');
  }
  if (i.visible) {
    // focus first: the server keeps the focus entries and trims prefetch past its cap
    for (const [label, prio] of Object.entries(i.tails)) if (prio === 'focus') out.set(`tail:${label}`, 'focus');
    for (const [label, prio] of Object.entries(i.tails)) if (prio !== 'focus') out.set(`tail:${label}`, 'prefetch');
  }
  return out;
}

/** the frame body for a set of keys. A hidden page keeps its slices (the
 *  server shrinks them) and drops every tail. */
export function toWant(keys: Map<string, Prio>, visible: boolean): WantSet {
  const slices: string[] = [];
  const focus: WantSet['tails'] = [];
  const prefetch: WantSet['tails'] = [];
  for (const [key, prio] of keys) {
    if (key.startsWith('slice:')) slices.push(key.slice(6));
    else if (visible && prio === 'focus') focus.push({ label: key.slice(5), prio });
    else if (visible) prefetch.push({ label: key.slice(5), prio: 'prefetch' });
  }
  slices.sort();
  return { slices, tails: [...focus, ...prefetch], visible };
}
