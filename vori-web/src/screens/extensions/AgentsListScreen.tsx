/**
 * `/extensions/agents` (agentsread, task 13) — the first Extensions area
 * with real writable data of its own beyond Skills. One `ExtensionList`
 * (extshell brief) holding two groups rather than two lists: **Yours**
 * (agents a user authored — each row's state cluster shows
 * modified/update/paused, same as any other area) and **Ginu's team**
 * (the six vault-seeded system agents, `agentspine`/task 10) — same
 * `ExtensionRow`, `locked` so it shows a lock glyph in the corner a
 * delete affordance would otherwise sit in and never reads as paused.
 *
 * `+ new agent` (`agentswrite`, task 14) opens the builder at
 * `/extensions/agents/new`. `install` has no door built yet, so it still
 * renders through the app's one not-wired-yet affordance rather than
 * doing nothing silently. `audit` is left out entirely (task 39's job) —
 * a dead button reads worse than one that's simply missing.
 *
 * Each row carries a small `Model override` button (`AgentModelOverride`)
 * that opens that agent's one engine + model line under the row; an agent
 * with an override shows a badge naming the model, and one without looks
 * exactly as before. `?tier=<tier>&override=open` — Settings › Engine's
 * per-tier "set a model per agent" link — filters to that tier's agents
 * with every override line already open.
 */
import { Page } from '../../components/Page';
import { Bot } from 'lucide-react';
import { useMemo, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import type { ExtensionRow as ExtensionRowData } from 'vori-types';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { Button } from '../../components/Button';
import { NotWiredButton } from '../../components/NotWired';
import { ExtensionList } from '../../extensions/shared/ExtensionList';
import { ExtensionRow } from '../../extensions/shared/ExtensionRow';
import { EmptyState } from '../../components/EmptyState';
import { Presence } from '../../components/Presence';
import { useExtensions } from '../../store/slices';
import { INTENT } from './intent';
import { ModelOverrideButton, ModelOverridePanel, OverrideBadge } from './AgentModelOverride';
import { ICON } from '../../components/icons'
import { ROW_RULE } from '../../components/Divider';
import { SayIt } from '../../extensions/shared/SayIt';

/** The area-specific fields `agents.py`'s `_facade_row` adds on top of the
 *  twelve every extension row carries — already on the slice today, no
 *  extra query needed to show them. */
export interface AgentExtensionRow extends ExtensionRowData {
  tier: string;
  mandate: string;
  spoken: string;
  /** permission modes §3.2: "" = the mandate's default; absent on an older server */
  ceiling?: string;
}

function byName(a: ExtensionRowData, b: ExtensionRowData): number {
  return a.name.localeCompare(b.name);
}

/** The computed slot label (decision 7a): the *current* name of whichever
 *  system agent occupies this exact tier×mandate pair, or `—` for one of
 *  the three legal pairs that deliberately isn't one of the six spine
 *  slots. Shared with the detail screen and the builder so the one rule
 *  lives in one place. */
export function slotLabel(rows: AgentExtensionRow[], tier: string, mandate: string): string {
  const spine = rows.find((r) => r.system && r.tier === tier && r.mandate === mandate);
  return spine ? spine.name : '—';
}

/** One agent row plus its override line, open or closed. */
function AgentRow({ r, locked, startOpen }: { r: AgentExtensionRow; locked: boolean; startOpen: boolean }) {
  const navigate = useNavigate();
  const [open, setOpen] = useState(startOpen);
  return (
    <div className={`flex flex-col last:after:hidden ${ROW_RULE.below}`}>
      <ExtensionRow
        name={r.name}
        useWhen={r.use_when}
        products={r.products}
        modified={r.modified}
        updateAvailable={r.update_available}
        locked={locked}
        enabled={r.enabled}
        onClick={() => navigate(`/extensions/agents/${r.slug}`)}
        badges={<>
          <span className="font-mono text-label text-fg-faint">{r.tier} · {r.mandate}</span>
          <OverrideBadge slug={r.slug} />
        </>}
        rowExtra={<ModelOverrideButton open={open} onToggle={() => setOpen(!open)} label={r.name} />}
      />
      <Presence>{open && <div className="pb-md"><ModelOverridePanel slug={r.slug} name={r.name} tier={r.tier} /></div>}</Presence>
    </div>
  );
}

export function AgentsListScreen() {
  const all = (useExtensions((s) => s.data.agents) ?? []) as AgentExtensionRow[];
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const tierFilter = params.get('tier');
  const startOpen = params.get('override') === 'open';
  const rows = tierFilter ? all.filter((r) => r.tier === tierFilter) : all;

  const { yours, team } = useMemo(() => {
    const yours = rows.filter((r) => !r.system).sort(byName);
    const team = rows.filter((r) => r.system).sort(byName);
    return { yours, team };
  }, [rows]);

  const row = (r: AgentExtensionRow, locked: boolean) => (
    <AgentRow key={`${r.slug}:${startOpen}`} r={r} locked={locked} startOpen={startOpen} />
  );

  return (
    <Page scroll header={{
      info: <InfoIcon surface="extensions-agents" />,
      description: <SayIt say={INTENT.agents.say} />,
      actions: <>
        <Button variant="primary" size="compact" onClick={() => navigate('/extensions/agents/new')}>New agent</Button>
        <NotWiredButton label="Install" />
      </>,
    }}>

      {tierFilter && (
        <p className="text-body text-fg-muted">
          Showing {tierFilter} agents.{' '}
          <Link to="/extensions/agents" style={{ color: 'var(--listening)' }}>show all</Link>
        </p>
      )}

      <ExtensionList
        isEmpty={rows.length === 0}
        emptyState={
          <EmptyState
            icon={<Bot size={ICON.nav} strokeWidth={1.5} />}
            message="no agents yet — an agent is a name, a when-to-use line, and a job"
            sayItHint={INTENT.agents.say}
          />
        }
      >
        <div className="flex flex-col gap-2xs pb-sm pt-2xs">
          <span className="font-mono text-label font-semibold uppercase text-fg-faint">Yours</span>
          {yours.length === 0 ? (
            <EmptyState
              icon={<Bot size={ICON.control} strokeWidth={1.5} />}
              message="none of your own yet"
              sayItHint={INTENT.agents.say}
            />
          ) : (
            yours.map((r) => row(r, false))
          )}
        </div>
        <div className="flex flex-col gap-2xs pt-md">
          <span className="font-mono text-label font-semibold uppercase text-fg-faint">Ginu's team</span>
          {team.map((r) => row(r, true))}
        </div>
      </ExtensionList>
    </Page>
  );
}
