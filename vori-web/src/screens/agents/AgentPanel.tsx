/**
 * The agent panel, once. The agents screen's card and the scratchpad's
 * "Open agent panel" occupant both render this — a header line saying who is
 * running the task and for how long, the summary, the coloured terminal and
 * the type-to-agent footer. Two surfaces, one renderer: the callers only
 * supply their own chrome (the card's maximise header, the pad's close row).
 */

import { useEffect, useState } from 'react';
import type { AgentRecord } from 'vori-types';
import { AgentInput } from '../../terminal/AgentInput';
import { Term } from '../../terminal/Term';
import { colorizeTailLine } from '../../terminal/colorize';
import { useAgentTerm } from '../../store/useAgentTerm';
import { Spinner, UpdatingBar } from '../../components/Loaders';
import { PaneHeader } from '../../components/Header';
import { useView } from '../../store/view';
import { RolePill } from '../../components/StatusPill';
import { ROW_RULE } from '../../components/Divider';

const LIVE = new Set(['spawned', 'running', 'blocked']);
const ENGINE_NAMES: Record<string, string> = {
  claude: 'Claude', codex: 'Codex', gemini: 'Gemini', kiro: 'Kiro',
};

/** `Claude`, `Codex`… — an unknown id shows as itself; empty (an older
 *  backend, or nothing spawned yet) is empty, never a guess. */
export function engineName(platform?: string): string {
  if (!platform) return '';
  return ENGINE_NAMES[platform] ?? platform;
}

/** What an agent is called on screen: the task's own title, written at
 *  spawn. An older record has none, so it is named by its label — never by
 *  a cut-down prompt. */
export function agentTitle(rec: Pick<AgentRecord, 'title' | 'label'>): string {
  return rec.title?.trim() || rec.label;
}

function fmt(s: number): string {
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

/** Run time in seconds: spawn → now while live, spawn → end once finished.
 *  null when the record has no start (older backend / queued) or no honest
 *  end — a finished record with no end time shows no duration, not a
 *  running clock. */
export function runSeconds(rec: AgentRecord, nowS: number): number | null {
  if (!rec.spawned_at) return null;
  if (LIVE.has(rec.status)) return Math.max(0, Math.floor(nowS - rec.spawned_at));
  const end = rec.terminal_at || rec.done_at || rec.updated_at;
  if (!end || end < rec.spawned_at) return null;
  return Math.floor(end - rec.spawned_at);
}

/** ticks once a second while `active`; a finished run holds still */
function useNowS(active: boolean): number {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    if (!active) return;
    setNow(Date.now() / 1000);
    const id = setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => clearInterval(id);
  }, [active]);
  return now;
}

export function AgentHeaderLine({ rec }: { rec: AgentRecord }) {
  const live = LIVE.has(rec.status);
  const secs = runSeconds(rec, useNowS(live));
  const engine = engineName(rec.platform);
  return (
    <PaneHeader data-testid="agent-header-line" className="font-mono text-body text-fg-muted">
      {engine && <span className="text-fg">{engine}</span>}
      {rec.model && <span>{rec.model}</span>}
      <RolePill role={rec.role} />
      {rec.platform_fallback && (
        <span className="text-fg-faint">fell back from {engineName(rec.platform_fallback)}</span>
      )}
      {secs !== null && (
        <span className="ml-auto shrink-0 text-fg-faint" data-testid="agent-run-time">
          {live ? fmt(secs) : `ran ${fmt(secs)}`}
        </span>
      )}
    </PaneHeader>
  );
}

export function AgentPanel({ rec, rows = 24, termPrio = 'focus' }: {
  rec: AgentRecord; rows?: number;
  /** how this panel's terminal is fed: `focus` (on screen), `prefetch` (a
   *  swipe away), or null (neither: no subscription, just the record's tail) */
  termPrio?: 'focus' | 'prefetch' | null;
}) {
  const theme = useView((s) => s.resolvedTheme); // Term rebuilds its palette per theme
  // History comes from `agent.tail` (a snapshot stitched to the stream by
  // seq); against a backend without it the hook falls back to rec.tail plus
  // the lines streamed in on this page.
  const term = useAgentTerm(rec.label, termPrio, rec.tail);
  const lines = term.lines.map(colorizeTailLine);
  const note = rec.summary || (rec.status === 'blocked' ? `Blocked — ${rec.question}` : '');
  return (
    <>
      <AgentHeaderLine rec={rec} />
      {note && (
        <div className="shrink-0 px-lg py-md text-body text-fg-muted">
          <span className="mr-sm font-mono text-label uppercase text-fg-faint">summary</span>
          {note}
        </div>
      )}
      {term.updating && <UpdatingBar label="Updating terminal" />}
      <div className="relative flex min-h-0 flex-1 flex-col bg-sunken">
        {term.truncated && (
          <button type="button" onClick={term.loadEarlier} disabled={term.updating}
                  className={`shrink-0 py-xs text-label text-fg-muted hover:text-fg disabled:opacity-50 ${ROW_RULE.below}`}>
            Load earlier lines
          </button>
        )}
        {term.loading && <Spinner label="Loading terminal" />}
        {term.error && (
          <div role="alert" className="flex shrink-0 items-center justify-center gap-sm py-sm text-label text-fg-muted">
            Couldn't load the terminal history.
            <button type="button" onClick={term.refresh} className="text-fg underline">Retry</button>
          </div>
        )}
        <div className="min-h-0 flex-1">
          <Term key={theme} lines={lines} rows={rows} offset={term.offset} epoch={term.epoch} />
        </div>
      </div>
      <AgentInput key={rec.label} label={rec.label} role={rec.role} />
    </>
  );
}
