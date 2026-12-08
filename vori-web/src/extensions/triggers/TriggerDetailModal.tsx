import { Presence } from '../../components/Presence';
import { EmptyLine } from '../../components/EmptyState';
import { pendingAct } from '../../components/pendingAction';
/**
 * The Triggers detail modal (`triggerui`, task 40) — composed from
 * `ExtensionDetail`'s `variant="modal"`, the same call the design makes for
 * Integrations (task 28): a trigger is `when`/`check`/`then` plus a status,
 * not a page's worth.
 *
 * Definition fields come from `ext.read` (`extensions/triggers.py`'s
 * envelope — `trigger_source`/`condition`/`action`, task 33); runtime facts
 * (`consecutive_errors`, `next_due_at`) come from the separate
 * `ext_activity.triggers` slice, joined by slug — see `format.ts`'s module
 * comment for why the two never merge.
 *
 * **"view raw"** swaps the three sections for the trigger's own YAML,
 * opened on the SAME review-surface/lease mechanism `agent_body_edit`
 * gives Agents (`AgentDetailScreen.tsx`'s "edit ›") — Monaco on the raw
 * file, `accept` commits it as one vault change. **audit** (deferred from
 * task 13) runs `vori/extensions/audit.py`'s cross-area pass and pushes
 * its findings as a markdown component on the scratchpad — this modal
 * never renders the findings itself, the same way `dreamer.run` doesn't
 * render its own pass.
 */
import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { AlertTriangle, Trash2 } from 'lucide-react';
import { useServerQuery } from '../../connection/query';
import { useWired } from '../../store/wired';
import { ExtensionDetail } from '../shared/ExtensionDetail';
import { EnableToggle } from '../shared/EnableToggle';
import { RunHistory } from '../shared/RunHistory';
import { ValidationRefusal } from '../shared/ValidationRefusal';
import { Button } from '../../components/Button';
import { NotWired, NotWiredButton } from '../../components/NotWired';
import { Tooltip } from '../../components/Tooltip';
import { useExtActivity, useExtensions } from '../../store/slices';
import { backoffNote, costWarning, sourceSummary, toYamlish, verdictSummary, whenNext, type TriggerActivity, type TriggerExtensionRow } from './format';
import { triggerDelete, triggerEnable, triggerPause } from './triggerVerb';
import { Tag } from '../../components/Tag';
import { ICON } from '../../components/icons'
import { ROW_RULE } from '../../components/Divider';

interface HookEventInfo {
  event: string;
  fires_at: string;
  workflow_capable: boolean;
  max_timeout_s: number;
}

interface TriggerReadResult {
  path: string;
  envelope: Record<string, unknown>;
  content_hash: string;
  modified: boolean | null;
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-sm">
      <span className="font-mono text-label font-semibold uppercase text-fg-faint">{title}</span>
      {children}
    </div>
  );
}

function conditionLabel(condition: TriggerExtensionRow['condition']): string {
  if (!condition) return 'none — the trigger fires whenever its source says look';
  if (condition.kind === 'script') return `runs \`${condition.run ?? '—'}\``;
  if (condition.kind === 'integration') return `probes integration \`${condition.integration ?? '—'}\``;
  if (condition.kind === 'agent') return `asks agent \`${condition.agent ?? '—'}\``;
  return condition.kind;
}

function actionLabel(action: TriggerExtensionRow['action']): string {
  if (action.kind === 'task') return `files a task for \`${action.agent ?? '—'}\`: ${action.brief ?? '—'}`;
  if (action.kind === 'call') return `calls \`${action.verb ?? '—'}\``;
  if (action.kind === 'workflow') return 'runs a workflow — not available yet';
  return action.kind;
}

function SourceStrip({ row }: { row: TriggerExtensionRow }) {
  const source = row.source;
  return (
    <div className="flex flex-wrap items-center gap-x-md gap-y-2xs font-mono text-body text-fg-faint">
      <span>
        {source
          ? `installed from ${source.kind}${source.url ? ` · ${source.url}` : ''}`
          : 'authored here — nothing to compare against'}
      </span>
      <span>modified: {row.modified === null ? '—' : row.modified ? 'yes' : 'no'}</span>
    </div>
  );
}

function ProductsField({ products }: { products: string[] }) {
  if (products.length === 0) return <EmptyLine>No products named</EmptyLine>;
  return (
    <div className="flex flex-wrap items-center gap-xs">
      {products.map((p) => (
        <Tag key={p}>
          {p}
        </Tag>
      ))}
    </div>
  );
}

/** "view raw" — the raw-YAML toggle. Presentational: the caller supplies
 *  `onEdit`, wired through `trigger_raw_edit` the same way `edit ›`'s
 *  `agent_body_edit` is on the Agents detail screen. */
function RawToggle({ raw, onToggle, onEdit, editWired }: {
  raw: boolean; onToggle: () => void; onEdit: () => void; editWired: boolean;
}) {
  return (
    <div className={`flex items-center gap-sm pt-md ${ROW_RULE.above}`}>
      <Button variant="ghost" size="compact" onClick={onToggle}>{raw ? 'form' : 'view raw'}</Button>
      {raw && (
        editWired
          ? <Button variant="ghost" size="compact" onClick={onEdit}>edit ›</Button>
          : <NotWiredButton label="edit ›" />
      )}
      <span className="flex-1" />
    </div>
  );
}

/** Delete is `ext trigger delete` (`TriggerVerbs`) — armed before it fires,
 *  and says what it will and will not take: the definition goes. */
function DeleteControl({ slug, wired, onDeleted }: {
  slug: string;
  wired: boolean;
  onDeleted: () => void;
}) {
  const [armed, setArmed] = useState(false);
  const [why, setWhy] = useState('');

  const runDelete = async () => {
    if (!armed) { setArmed(true); return; }
    const r = await triggerDelete(slug);
    if (!r.ok) { setWhy(r.message); setArmed(false); return; }
    onDeleted();
  };

  if (!wired) {
    return (
      <Tooltip content="not wired to a backend yet">
        <span className="inline-flex cursor-not-allowed">
          <button
            disabled
            className="pointer-events-none flex cursor-not-allowed items-center gap-xs rounded-sm border border-line px-md py-xs text-body text-fg-faint"
          >
            <Trash2 size={ICON.inline} strokeWidth={1.5} /> delete
          </button>
        </span>
      </Tooltip>
    );
  }

  return (
    <>
      <Button variant="danger" size="compact" onClick={runDelete}>
        {armed ? 'really delete' : 'delete'}
      </Button>
      <Presence>{armed && (
        <p className="text-label text-fg-faint">
          This takes the definition and nothing else.
        </p>
      )}</Presence>
      {why && <ValidationRefusal message={why} />}
    </>
  );
}

/** The hook-only half of "when" (task 46 `hookui`): which of the six
 *  lifecycle points it sits on. `eventInfo` is `undefined` while
 *  `ext.hook_events` hasn't answered yet (or isn't wired) — the event name
 *  alone, already on the row, still renders. */
function HookWhen({ row, eventInfo }: {
  row: TriggerExtensionRow;
  eventInfo?: HookEventInfo;
}) {
  const event = row.trigger_source.event ?? '—';
  return (
    <>
      <p className="text-body text-fg-muted">
        <code className="font-mono text-body">{event}</code>
        {eventInfo && ` — fires at ${eventInfo.fires_at}`}
      </p>
      <p className="font-mono text-label text-fg-faint">
        held for up to {row.trigger_source.timeout_s ?? '—'}s
      </p>
    </>
  );
}

/** The `may_change` diff-on-fire history (task 41's `RunHistory`, shared
 *  with Workflows) — bounded to a fixed height inside the modal so
 *  `RunHistory`'s own two-pane `flex-1` has something to size against; a
 *  link out to the full page (`/extensions/triggers/:slug/runs`) is the
 *  same route the design gives every trigger's run log. */
function HookRunHistory({ slug }: { slug: string }) {
  const navigate = useNavigate();
  return (
    <Section title="diff on fire">
      <div className="flex h-64 flex-col">
        <RunHistory kind="trigger" slug={slug} />
      </div>
      <Button variant="ghost" size="compact" onClick={() => navigate(`/extensions/triggers/${slug}/runs`)}>
        open full run history ›
      </Button>
    </Section>
  );
}

export function TriggerDetailModal({ slug, open, onClose, onEdit }: {
  slug: string | null;
  open: boolean;
  onClose: () => void;
  /** the list swaps this modal for the edit one */
  onEdit?: () => void;
}) {
  const rows = (useExtensions((s) => s.data.triggers) ?? []) as TriggerExtensionRow[];
  const activityRows = useExtActivity((s) => s.data.triggers) as TriggerActivity[];
  const row = slug ? rows.find((r) => r.slug === slug) : undefined;
  const activity = slug ? activityRows.find((a) => a.slug === slug) : undefined;
  const wired = useWired({ acts: ['trigger_verb'] });
  const read = useServerQuery<TriggerReadResult>(
    'ext.read', { kind: 'trigger', slug: slug ?? '' }, { enabled: open && !!slug },
  );
  const isHook = row?.mode === 'hook';
  const eventsWired = useWired({ queries: ['ext.hook_events'] });
  const events = useServerQuery<{ events: HookEventInfo[] }>(
    'ext.hook_events', {}, { enabled: open && isHook && eventsWired.wired },
  );
  const eventInfo = events.data?.events.find((e) => e.event === row?.trigger_source.event);
  const [why, setWhy] = useState('');
  const [raw, setRaw] = useState(false);
  const rawEditWired = useWired({ acts: ['trigger_raw_edit'] });

  // Clear error on modal close or slug change
  useEffect(() => { setWhy(''); }, [open, slug]);

  // A closed modal with nothing ever opened: still mount `ExtensionDetail`
  // so its own presence handling stays in control, just with `open` false.
  if (!row) {
    return <ExtensionDetail variant="modal" open={false} onClose={onClose} name="" />;
  }

  const warning = costWarning(row.trigger_source, row.condition);
  const backoff = backoffNote(row.trigger_source, activity);

  const editRaw = () => { return pendingAct('trigger_raw_edit', { slug: row.slug }, (ok, r) => {
      if (!ok) setWhy(r);
    });
  };

  const toggle = async () => {
    if (!slug || !row) return;
    const r = await triggerEnable(slug, !row.enabled);
    if (!r.ok) setWhy(r.message);
  };

  const pause = async () => {
    if (!slug) return;
    const r = await triggerPause(slug);
    if (!r.ok) setWhy(r.message);
  };

  return (
    <ExtensionDetail
      variant="modal"
      open={open}
      onClose={onClose}
      name={row.name}
      useWhen={row.use_when}
      headerExtra={
        <div className="flex flex-wrap items-center gap-md">
          <span className="flex items-center gap-sm font-mono text-label text-fg-faint">
            {wired.wired ? (
              <EnableToggle enabled={row.enabled} onToggle={toggle} label={row.name} />
            ) : (
              <Tooltip content="not wired to a backend yet">
                <span className="inline-flex">
                  <EnableToggle enabled={row.enabled} onToggle={() => {}} disabled label={row.name} />
                </span>
              </Tooltip>
            )}
            {activity?.spent_outcome
              ? (activity.spent_outcome === 'missed' ? 'missed' : 'done')
              : row.enabled ? 'watching' : 'paused'}
          </span>
          {(activity?.consecutive_errors ?? 0) > 0 && (
            <Tooltip content={backoff ?? 'checks have been failing'}>
              <Tag tone="status" color="error" className="gap-2xs">
                <AlertTriangle size={ICON.micro} strokeWidth={1.5} /> error
              </Tag>
            </Tooltip>
          )}
          <Tag>
            {whenNext(row.trigger_source, activity)}
          </Tag>
        </div>
      }
      sourceStrip={<SourceStrip row={row} />}
      footer={(
        <div className="flex w-full flex-wrap items-center gap-sm">
          {wired.wired && onEdit
            ? <Button size="compact" onClick={onEdit}>edit</Button>
            : <NotWiredButton label="edit" />}
          {row.enabled && wired.wired && (
            <Button variant="ghost" size="compact" onClick={pause}>pause</Button>
          )}
          <span className="flex-1" />
          <DeleteControl slug={row.slug} wired={wired.wired} onDeleted={onClose} />
        </div>
      )}
    >
      {why && <ValidationRefusal message={why} />}

      {raw ? (
        read.data ? (
          <pre className="max-h-[50vh] overflow-auto whitespace-pre-wrap rounded-md border border-line bg-raised p-md font-mono text-body text-fg">
            {toYamlish(read.data.envelope)}
          </pre>
        ) : (
          <NotWired what="extensions · trigger definition (ext.read)" />
        )
      ) : (
        <div className="flex flex-col gap-xl">
          <Section title="when">
            {isHook
              ? <HookWhen row={row} eventInfo={eventInfo} />
              : <p className="text-body text-fg-muted">{sourceSummary(row.trigger_source)}</p>}
            {activity?.spent_detail && (
              <p className="text-body text-fg-faint">{activity.spent_detail}</p>
            )}
          </Section>

          <Section title="check">
            <p className="text-body text-fg-muted">{conditionLabel(row.condition)}</p>
            {warning && <ValidationRefusal message={warning} />}
          </Section>

          {isHook && (
            <Section title="verdict">
              <p className="text-body text-fg-muted">{verdictSummary(row.on_hang, row.may_change)}</p>
            </Section>
          )}

          <Section title="then">
            <p className="text-body text-fg-muted">{actionLabel(row.action)}</p>
            <Presence>{row.action.act_now === true && (
              <p className="font-mono text-label text-fg-faint">acts immediately — never queue-and-tell</p>
            )}</Presence>
          </Section>

          <Section title="products">
            <ProductsField products={row.products} />
          </Section>

          {isHook && row.may_change && <HookRunHistory slug={row.slug} />}
        </div>
      )}

      <RawToggle raw={raw} onToggle={() => setRaw((v) => !v)} onEdit={editRaw} editWired={rawEditWired.wired} />
    </ExtensionDetail>
  );
}
