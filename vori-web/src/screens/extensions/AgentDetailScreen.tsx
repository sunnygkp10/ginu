import { Page } from '../../components/Page';
import { pendingAct } from '../../components/pendingAction';
import { LoadingLine } from '../../components/Loaders';
import { Presence } from '../../components/Presence';
/**
 * `/extensions/agents/:slug` (agentsread, task 13). Summary fields (name,
 * spoken form, use-when, tier/mandate, products, source, enabled) come
 * off the `extensions` slice row the list already has; the body is a
 * query (`ext.read`, design §2.9 — "a body is a query"), rendered through
 * `MarkdownView`, the app's one prose renderer.
 *
 * **AG-26** (decision 6/task 11): the mandate chip must say plainly
 * whether the harness actually enforces it or it's prompt text the model
 * merely reads. `read_only` is the one mandate the permission gate checks
 * before a tool runs (`vori/permissions.py`); `tests` and `code` are
 * never checked there — blurring that distinction would let someone trust
 * a boundary that isn't real.
 *
 * The **slot** chip is computed here, not fetched: the pair's slot is
 * whichever of the six vault-seeded system agents (already in `rows`,
 * `system: true`) currently carries that exact tier×mandate, read by its
 * *current* name (a rename must show immediately, decision 6's
 * implementation trap) — the same rule `agent_verbs.slot_label` applies
 * server-side, just against data already on the wire instead of a second
 * fetch.
 *
 * **Delete** (`agentswrite`, task 14) calls `agent_references` before its
 * confirmation — the small cross-area "what references this" seam
 * (`vori/extensions/references.py`), with triggers and workflow steps
 * both registered as scanners (fix B1). Never offered on a system agent
 * (`locked`).
 *
 * **Editing the body** (`agentswrite`, task 14) reuses the exact
 * review-surface/lease mechanism Work's `note_edit` gives its own
 * editable prose — never a second editing path. `edit ›` calls
 * `agent_body_edit`, which opens the SAME lease `_work_review_open` opens
 * for a stage or a note, just against this agent's own file; this screen
 * hosts the SAME scratchpad panel Home and Work do (`panel.tsx`'s own
 * docstring: "for any page that hosts it"), as a third page, not a fork
 * of it. Enabling/disabling still has no live verb wired onto this
 * screen — it renders for real, in the position the design puts it, but
 * disabled with the app's one "not wired yet" affordance.
 */
import { Trash2 } from 'lucide-react';
import { useState, type ReactNode } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import type { ExtensionRow as ExtensionRowData } from 'vori-types';
import { Breadcrumb } from '../../app/crumbs';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { useServerQuery } from '../../connection/query';
import { Button } from '../../components/Button';
import { ExtensionDetail } from '../../extensions/shared/ExtensionDetail';
import { ValidationRefusal } from '../../extensions/shared/ValidationRefusal';
import { NotWired } from '../../components/NotWired';
import MarkdownView from '../../scratchpad/MarkdownView';
import { markUserGesture, useLocalScratchpadOwner } from '../../scratchpad/occupant';
import { ScratchpadColumn, ScratchpadSheet, useScratchpadPanel } from '../../scratchpad/panel';
import { useExtensions } from '../../store/slices';
import { slotLabel, type AgentExtensionRow } from './AgentsListScreen';
import { AgentCeiling } from './AgentCeiling';
import { ModelOverrideButton, ModelOverridePanel, useAgentOverride } from './AgentModelOverride';
import { Tag } from '../../components/Tag';
import { ICON } from '../../components/icons'

interface AgentReadResult {
  path: string;
  body: string;
  modified: boolean | null;
}

function article(word: string): string {
  return /^[aeiou]/i.test(word) ? 'an' : 'a';
}

export function mandateIndicator(mandate: string): string {
  return mandate === 'read_only' ? 'enforced' : 'prompt-only';
}

/** One read-first row: label in muted, value as plain text. A value that
 *  can be changed carries its own action beside it; a locked value carries
 *  nothing at all. */
function Fact({ label, children, action }: { label: string; children: ReactNode; action?: ReactNode }) {
  return (
    <div className="flex min-h-8 flex-wrap items-center gap-x-md gap-y-2xs py-xs">
      <dt className="w-40 shrink-0 text-body text-fg-muted">{label}</dt>
      <dd className="flex min-w-0 flex-1 flex-wrap items-center gap-sm text-body text-fg">{children}{action}</dd>
    </div>
  );
}

function capitalise(word: string): string {
  return word ? word[0].toUpperCase() + word.slice(1) : word;
}

/** What a mandate lets the agent do, in plain words — and whether the
 *  harness checks it (AG-26): only `read_only` is enforced. */
export function mandateWords(mandate: string): string {
  if (mandate === 'read_only') return 'Nothing: it only reads. Enforced by the permission gate.';
  if (mandate === 'tests') return 'Tests only. It is asked, not forced, to leave other code alone.';
  return 'Code and tests, with no limit beyond its own tools.';
}

export function sourceWords(row: ExtensionRowData): string {
  const source = row.source;
  if (!source) return 'Written here';
  return `Installed from ${source.kind}${source.url ? ` · ${source.url}` : ''}`;
}

export function updateWords(autoUpdate: string): string {
  if (autoUpdate === 'on') return 'Automatic';
  if (autoUpdate === 'off') return 'Manual';
  return 'Follows the Extensions setting';
}

/** delete: check `agent_references` first (task 14's seam), then confirm.
 *  `checking`/`refs`/`confirming` are three real states, not one boolean —
 *  a caller must see the reference check (triggers, workflow steps) happen
 *  before the confirmation appears, never a confirmation that skipped it. */
function DeleteControl({ slug, onDeleted, onError }: {
  slug: string; onDeleted: () => void; onError: (msg: string) => void;
}) {
  const [checking, setChecking] = useState(false);
  const [refs, setRefs] = useState<string[] | null>(null);

  const start = () => {
    setChecking(true); return pendingAct('agent_references', { slug }, (ok, r, data) => {
      setChecking(false);
      if (!ok) { onError(r); return; }
      setRefs((data as { refs?: string[] } | undefined)?.refs ?? []);
    });
  };

  if (checking) {
    return <LoadingLine>Checking what references this…</LoadingLine>;
  }

  if (refs !== null) {
    return (
      <span className="flex items-center gap-sm">
        <span className="font-mono text-body text-fg-faint">
          {refs.length === 0
            ? 'nothing references this agent — delete it?'
            : `referenced by ${refs.join(', ')} — delete anyway?`}
        </span>
        <Button variant="danger" size="compact" onClick={() => { return pendingAct('agent_delete', { slug }, (ok, r) => {
            if (!ok) { onError(r); setRefs(null); return; }
            onDeleted();
          });
        }}>yes, delete</Button>
        <Button variant="ghost" size="compact" onClick={() => setRefs(null)}>cancel</Button>
      </span>
    );
  }

  return (
    <Button variant="ghost" size="compact" onClick={start}>
      <span className="flex items-center gap-xs"><Trash2 size={ICON.inline} strokeWidth={1.5} /> delete</span>
    </Button>
  );
}

export function AgentDetailScreen() {
  const { slug = '' } = useParams();
  const navigate = useNavigate();
  const rows = (useExtensions((s) => s.data.agents) ?? []) as AgentExtensionRow[];
  const row = rows.find((r) => r.slug === slug);
  const read = useServerQuery<AgentReadResult>('ext.read', { kind: 'agent', slug });
  const [why, setWhy] = useState('');
  const [overrideOpen, setOverrideOpen] = useState(false);
  const override = useAgentOverride(slug);
  const owner = useLocalScratchpadOwner();
  const shell = useScratchpadPanel(owner);

  if (!row) {
    return (
      <Page>
        <Breadcrumb />
        <p className="text-body text-fg-muted">
          No agent named <span className="font-mono">{slug}</span>.{' '}
          <Link to="/extensions/agents" style={{ color: 'var(--listening)' }}>back to agents</Link>
        </p>
      </Page>
    );
  }

  const spoken = row.spoken || `${article(row.name)} ${row.name}`;
  const slot = slotLabel(rows, row.tier, row.mandate);

  const editBody = () => {
    markUserGesture(); return pendingAct('agent_body_edit', { slug: row.slug }, (ok, r) => {
      if (!ok) setWhy(r);
    });
  };

  return (
    <div className="grid h-full"
         style={{ gridTemplateColumns: shell.columns, gridTemplateRows: 'minmax(0, 1fr)', transition: shell.transition }}>
      <Page scroll natural className="min-h-0">
        <div className="flex items-center gap-md empty:hidden">
          <Breadcrumb />
          <InfoIcon surface="extensions-agents" />
        </div>

        {why && <ValidationRefusal message={why} />}

        <ExtensionDetail
          name={row.name}
          spoken={spoken}
          useWhen={row.use_when}
          headerExtra={
            <dl className="flex flex-col py-sm">
              <Fact label="Status">{row.enabled ? 'Enabled' : 'Paused'}</Fact>
              <Fact label="Thinking depth">{capitalise(row.tier)}</Fact>
              <Fact label="Allowed to change">{mandateWords(row.mandate)}</Fact>
              {slot !== '—' && slot !== row.name && <Fact label="Role">{slot}</Fact>}
              <Fact
                label="Model"
                action={(
                  <ModelOverrideButton open={overrideOpen} onToggle={() => setOverrideOpen(!overrideOpen)} label={row.name} text={override ? 'Change' : 'Choose'} />
                )}
              >
                {override ? <span className="font-mono">{override.model}</span> : <span>Default for its depth</span>}
              </Fact>
              <Fact label="Products">
                {row.products.length > 0
                  ? row.products.map((p) => <Tag key={p}>{p}</Tag>)
                  : <span className="text-fg-faint">None set</span>}
              </Fact>
              <Fact label="Source">{sourceWords(row)}</Fact>
              {row.source && <Fact label="Updates">{updateWords(String(row.auto_update))}</Fact>}
              {row.system && <Fact label="Editing">Built in: only the name, spoken form and body can change.</Fact>}
            </dl>
          }
        >
          <div className="flex flex-col gap-xl">
            {!row.system && (
              <div className="flex items-center">
                <DeleteControl
                  slug={row.slug}
                  onError={setWhy}
                  onDeleted={() => navigate('/extensions/agents')}
                />
              </div>
            )}
            <Presence>{overrideOpen && <div><ModelOverridePanel slug={row.slug} name={row.name} tier={row.tier} /></div>}</Presence>
            <AgentCeiling slug={row.slug} mandate={row.mandate} system={row.system} ceiling={row.ceiling} />

            <div className="flex flex-col gap-sm">
              <div className="flex items-center gap-sm">
                <span className="font-mono text-label font-semibold uppercase text-fg-faint">body</span>
                <span className="flex-1" />
                <Button variant="ghost" size="compact" onClick={editBody}>edit ›</Button>
              </div>
              {read.data ? (
                <MarkdownView text={read.data.body} />
              ) : (
                <NotWired what="extensions · agent body (ext.read)" />
              )}
            </div>
          </div>
        </ExtensionDetail>
      </Page>
      <ScratchpadColumn shell={shell} />
      <ScratchpadSheet shell={shell} full label="back to the agent" />
    </div>
  );
}
