/**
 * Reading a projection slice, with the slice it was cut from as the
 * fallback (on-demand remote design §6). A projection (`agents_news`,
 * `agents_live`) is a small copy of `agents` that a scoped phone can hold
 * without the whole registry. An older backend serves neither, and the
 * reader then drops to `agents`, exactly as before — `useWired` is how it
 * tells. Before the first hello nothing is known to be served, so the
 * fallback holds then too: it is today's behaviour.
 */

import type { AgentRecord } from 'vori-types';
import { useAgents, useAgentsLive, useAgentsNews } from './slices';
import { useWiredStore } from './wired';

/** the statuses the nav counts as running — AgentsScreen's `RUNNING`, kept
 *  here so the attention stage does not import a whole screen */
const RUNNING = new Set(['spawned', 'running', 'blocked']);

/** This client is being pushed only what it wants (`hello.features` has
 *  `scoped`): slices outside its `want` do not arrive. False against an
 *  older server and against any server with the kill switch off. */
export function useScoped(): boolean {
  return useWiredStore((s) => s.features.has('scoped'));
}

/** The agent records an agents-style screen lists, newest data first:
 *  `agents_live` on a scoped client (the full `agents` slice is not pushed
 *  to it), the full `agents` slice otherwise — which is what every client
 *  read before, so nothing moves for a desktop. */
export function useLiveAgents(): { agents: Record<string, AgentRecord>; slice: 'agents' | 'agents_live' } {
  const scoped = useScoped();
  const served = useServes('agents_live');
  const live = useAgentsLive((s) => s.data.agents);
  const full = useAgents((s) => s.data.agents);
  return scoped && served
    ? { agents: live ?? {}, slice: 'agents_live' }
    : { agents: full ?? {}, slice: 'agents' };
}

/** the server has said it serves this slice (a hello has been applied) */
export function useServes(slice: string): boolean {
  return useWiredStore((s) => s.ready && s.slices.has(slice));
}

/** the records the bell reads: `agents_news`, else the full `agents` */
export function useNewsAgents(): Record<string, AgentRecord> {
  const served = useServes('agents_news');
  const news = useAgentsNews((s) => s.data.agents);
  const agents = useAgents((s) => s.data.agents);
  return (served ? news : agents) ?? {};
}

/** the nav's running-agents count: `agents_live`, else the full `agents`.
 *  The selector returns the number, so a record churning under a lane
 *  that is still running re-renders nothing. */
export function useRunningCount(): number {
  const served = useServes('agents_live');
  const count = (agents: Record<string, AgentRecord> | undefined) =>
    Object.values(agents ?? {}).filter((r) => RUNNING.has(r.status)).length;
  const live = useAgentsLive((s) => count(s.data.agents));
  const full = useAgents((s) => (served ? 0 : count(s.data.agents)));
  return served ? live : full;
}
