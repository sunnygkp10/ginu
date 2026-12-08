/**
 * Live tab (mobile nav v2, tasks.md §2.1, D1): a hub of three status cards —
 * Agents, Tasks, Shell — each a link to the surface it summarises and each
 * answering "do I need to go in". Everything here is derived from slices the
 * phone already holds; the one extra fetch is the archive count, the same
 * poll the Agents screen runs. On desktop the route is not a page and
 * replaces itself with /agents.
 *
 * A card whose slice has not arrived, or is catching up, shows its loading
 * state — never a zero or an old number.
 */

import { Page } from '../../components/Page';
import { GitBranch, Kanban, Terminal } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Navigate } from 'react-router-dom';
import type { AgentRecord } from 'vori-types';
import { useIsDesktop } from '../../app/useBreakpoint';
import { HubCard, HubEmpty, HubLine } from '../../components/HubCard';
import { StateGlyph } from '../../components/StateGlyph';
import { engineName } from '../agents/AgentPanel';
import { RUNNING } from '../agents/AgentsScreen';
import { isBusy, isRunning, needsAttention, shellGlyph, shellPath } from '../shell/shellState';
import { inFinishedWindow, lane } from '../tasks/shared';
import { useAgents, useShells, useSliceFresh } from '../../store/slices';
import { useWired } from '../../store/wired';

const MAX_LINES = 3;

/** a clock that moves every `ms`, for run timers that read in minutes */
function useNow(ms: number): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(t);
  }, [ms]);
  return now;
}

/** `45s`, `14m`, `1h 4m` — how long a run has been going */
export function runTime(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

const titleOf = (r: AgentRecord) => r.title || r.label;

/** Where a card stands. `loading` until the server has said what it serves
 *  and the slice has arrived and caught up; `unavailable` only when a hello
 *  has landed and this server does not serve the slice. */
function useCardState(slice: 'agents' | 'shells'): 'loading' | 'unavailable' | 'ready' {
  const { ready, wired } = useWired({ slices: [slice] });
  const fresh = useSliceFresh(slice);
  if (!ready) return 'loading';
  if (!wired) return 'unavailable';
  return fresh ? 'ready' : 'loading';
}

function AgentsCard() {
  const state = useCardState('agents');
  const wired = state === 'ready';
  const agents = useAgents((s) => s.data.agents);
  const now = useNow(15_000);
  const running = Object.values(agents ?? {})
    .filter((r) => RUNNING.has(r.status))
    .sort((a, b) => (a.spawned_at ?? 0) - (b.spawned_at ?? 0));
  return (
    <HubCard to="/agents" icon={GitBranch} name="Agents" loading={state === 'loading'}
             number={wired ? running.length : undefined}
             caption={wired ? 'running' : 'not available here'}>
      {wired && (running.length === 0
        ? <HubEmpty>No agents running</HubEmpty>
        : running.slice(0, MAX_LINES).map((r) => {
            const detail = [engineName(r.platform), r.model, r.role].filter(Boolean).join(' · ');
            return (
              <HubLine key={r.label} glyph={<StateGlyph state={r.status === 'blocked' ? 'blocked' : 'running'} />}
                       tail={r.spawned_at ? runTime(now / 1000 - r.spawned_at) : undefined}>
                {r.label}{detail && <span className="text-fg-muted"> · {detail}</span>}
              </HubLine>
            );
          }))}
    </HubCard>
  );
}

function TasksCard() {
  const state = useCardState('agents');
  const wired = state === 'ready';
  const agents = useAgents((s) => s.data.agents);
  const records = Object.values(agents ?? {});
  const blocked = records.filter((r) => lane(r) === 'blocked')
    .sort((a, b) => (a.updated_at ?? 0) - (b.updated_at ?? 0));
  // the board's own counts: NEXT UP is the loose queue, DONE the rolling window
  const running = records.filter((r) => lane(r) === 'running').length;
  const nextUp = records.filter((r) => r.status === 'queued' && !(r.project_slug ?? '')).length;
  const done = records.filter((r) => lane(r) === 'done' && inFinishedWindow(r)).length;
  const onBoard = blocked.length + running + nextUp + done;
  return (
    <HubCard to="/tasks" icon={Kanban} name="Tasks" loading={state === 'loading'}
             number={wired ? blocked.length : undefined} accent={wired && blocked.length > 0}
             caption={wired ? 'needs you' : 'not available here'}>
      {wired && (onBoard === 0
        ? <HubEmpty>No tasks on the board</HubEmpty>
        : (
          <>
            {blocked.slice(0, MAX_LINES - 1).map((r) => (
              <HubLine key={r.label} glyph={<StateGlyph state="blocked" />}>
                {titleOf(r)}<span className="text-fg-muted"> — blocked on a question</span>
              </HubLine>
            ))}
            <HubLine><span className="text-fg-muted">{running} running · {nextUp} next up · {done} done</span></HubLine>
          </>
        ))}
    </HubCard>
  );
}

function ShellCard() {
  const state = useCardState('shells');
  const wired = state === 'ready';
  const shells = useShells((s) => s.data.shells);
  const open = (shells ?? []).filter(isRunning);
  return (
    <HubCard to="/shell" icon={Terminal} name="Shell" loading={state === 'loading'}
             number={wired ? open.length : undefined}
             caption={!wired ? 'not available here' : open.length === 1 ? 'shell open' : 'shells open'}>
      {wired && (open.length === 0
        ? <HubEmpty>No shells open</HubEmpty>
        : open.slice(0, MAX_LINES).map((row) => (
            <HubLine key={row.id} glyph={<StateGlyph state={shellGlyph(row)} />}
                     tail={needsAttention(row) ? 'attention' : isBusy(row) ? 'busy' : 'idle'}>
              {row.name}
              {shellPath(row) && <span className="font-mono text-label text-fg-muted"> {shellPath(row)}</span>}
            </HubLine>
          )))}
    </HubCard>
  );
}

export function LiveScreen() {
  const isDesktop = useIsDesktop();
  if (isDesktop) return <Navigate replace to="/agents" />;
  return (
    <Page scroll className="vori-bounce">
      <AgentsCard />
      <TasksCard />
      <ShellCard />
    </Page>
  );
}
