import { Page } from '../../components/Page';
import { EmptyLine } from '../../components/EmptyState';
/**
 * `/extensions/triggers` (`triggerui`, task 40). A list (task 7's
 * `ExtensionList`/`ExtensionRow`) and a row click opens `TriggerDetailModal`
 * — a modal, not a page, the same call the design makes for Integrations
 * (task 28): a trigger is four fields and a status, not a page's worth.
 *
 * Definition rows come off `extensions.triggers` (`ext.list`/the façade);
 * runtime rows — `next_due_at`, `consecutive_errors`, the rest — come off
 * the separate, higher-volatility `ext_activity.triggers` (design §2.9),
 * joined here by slug rather than merged upstream, so a trigger's own
 * countdown never re-broadcasts every other area's definitions. Nothing
 * has wired the engine's own contribution to that slice into a live
 * session yet (`vori/triggers.py`'s `view()`, task 40's own addition) —
 * until it is, every row reads its `when-next` off `trigger_source` alone
 * and the error chip stays off, which is the honest state, not a bug.
 */
import { AlarmClock, Bot, Clock, FileClock, Radio, Rocket } from 'lucide-react';
import { useMemo, useState } from 'react';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { NotWiredButton } from '../../components/NotWired';
import { Tooltip } from '../../components/Tooltip';
import { Segmented } from '../../components/Segmented';
import { Button } from '../../components/Button';
import { useWired } from '../../store/wired';
import { connection } from '../../connection/connection';
import { ExtensionList } from '../shared/ExtensionList';
import { ExtensionRow } from '../shared/ExtensionRow';
import { EmptyState } from '../../components/EmptyState';
import { useExtActivity, useExtensions } from '../../store/slices';
import { INTENT } from '../../screens/extensions/intent';
import { TriggerDetailModal } from './TriggerDetailModal';
import { TriggerEditModal } from './TriggerEditModal';
import { backoffNote, sourceSummary, triggerState, type TriggerActivity, type TriggerExtensionRow } from './format';
import { triggerEnable, triggerPause } from './triggerVerb';
import { SayIt } from '../shared/SayIt';
import { ICON } from '../../components/icons'

const FILTERS = ['all', 'watching', 'hooks', 'paused', 'needs attention'] as const;
type Filter = (typeof FILTERS)[number];

function byName(a: TriggerExtensionRow, b: TriggerExtensionRow): number {
  return a.name.localeCompare(b.name);
}

function ModeGlyph({ mode }: { mode: string }) {
  // "hook" is task 46's addition (`SOURCE_KINDS` doesn't accept it yet on
  // the definition side) — the glyph is ready the moment a row reports it.
  const Icon = mode === 'hook' ? Bot : Radio;
  return (
    <Tooltip content={mode === 'hook' ? 'a hook — fires inside another action, not on its own clock' : 'a standing watch'}>
      <Icon size={ICON.micro} strokeWidth={1.5} className="shrink-0 text-fg-faint" aria-label={mode} />
    </Tooltip>
  );
}

function sourceIcon(kind: string) {
  if (kind === 'schedule') return Clock;
  if (kind === 'at') return AlarmClock;
  if (kind === 'file_change') return FileClock;
  if (kind === 'startup') return Rocket;
  return Radio;
}

function statusOf(row: TriggerExtensionRow, activity?: TriggerActivity): 'done' | 'missed' | 'paused' | 'error' | 'watching' {
  // A spent one-shot (`at`) will not run again, so neither paused nor
  // watching would be true — the backend's `_activity_status` says the same.
  if (activity?.spent_outcome) return activity.spent_outcome === 'missed' ? 'missed' : 'done';
  if (!row.enabled) return 'paused';
  if ((activity?.consecutive_errors ?? 0) > 0) return 'error';
  return 'watching';
}

function needsAttention(row: TriggerExtensionRow, activity?: TriggerActivity): boolean {
  return statusOf(row, activity) === 'error';
}

function AuditButton() {
  const wired = useWired({ acts: ['trigger_audit'] });
  const [running, setRunning] = useState(false);
  if (!wired.wired) return <NotWiredButton label="Audit" />;
  return (
    <Button pending={running} variant="secondary" size="compact"
      disabled={running}
      onClick={() => {
        setRunning(true);
        connection.act('trigger_audit', {}, () => setRunning(false));
      }}
    >
      {running ? 'Auditing…' : 'Audit'}
    </Button>
  );
}

export function TriggersList() {
  const rows = useExtensions((s) => s.data.triggers) as TriggerExtensionRow[];
  const activityRows = useExtActivity((s) => s.data.triggers) as TriggerActivity[];
  const wired = useWired({ acts: ['trigger_verb'] });
  const [filter, setFilter] = useState<Filter>('all');
  const [openSlug, setOpenSlug] = useState<string | null>(null);
  const [modalOpen, setModalOpen] = useState(false);
  // `editSlug` null with `editOpen` true is the create
  const [editSlug, setEditSlug] = useState<string | null>(null);
  const [editOpen, setEditOpen] = useState(false);

  const openEdit = (slug: string | null) => {
    setModalOpen(false);
    setEditSlug(slug);
    setEditOpen(true);
  };

  const activityBySlug = useMemo(() => {
    const m = new Map<string, TriggerActivity>();
    for (const a of activityRows) m.set(a.slug, a);
    return m;
  }, [activityRows]);

  const filtered = useMemo(() => {
    const sorted = [...rows].sort(byName);
    if (filter === 'all') return sorted;
    if (filter === 'watching') return sorted.filter((r) => statusOf(r, activityBySlug.get(r.slug)) === 'watching');
    if (filter === 'hooks') return sorted.filter((r) => r.mode === 'hook');
    if (filter === 'paused') return sorted.filter((r) => !r.enabled);
    return sorted.filter((r) => needsAttention(r, activityBySlug.get(r.slug)));
  }, [rows, filter, activityBySlug]);

  return (
    <Page scroll header={{
      info: <InfoIcon surface="extensions-triggers" />,
      description: <SayIt say={INTENT.triggers.say} />,
      actions: <>
        {wired.wired ? (
          <Button variant="primary" size="compact" onClick={() => openEdit(null)}>New trigger</Button>
        ) : <NotWiredButton label="New trigger" />}
        <AuditButton />
      </>,
    }}>

      <ExtensionList
        isEmpty={rows.length === 0}
        emptyState={
          <EmptyState
            icon={<Radio size={ICON.nav} strokeWidth={1.5} />}
            message="No triggers yet. New trigger sets one up: when it fires, and what it does"
            sayItHint={INTENT.triggers.say}
          />
        }
      >
        <div className="flex items-center pb-sm">
          <Segmented options={FILTERS} value={filter} onChange={setFilter} />
        </div>

        {filtered.length === 0 ? (
          <EmptyLine className="py-lg text-center">No triggers match this filter</EmptyLine>
        ) : (
          filtered.map((row) => {
            const activity = activityBySlug.get(row.slug);
            const status = statusOf(row, activity);
            const Icon = sourceIcon(row.trigger_source?.kind ?? '');
            const backoff = backoffNote(row.trigger_source, activity);
            const state = triggerState(row.trigger_source, { enabled: row.enabled, mode: row.mode }, activity);
            const tipFor = status === 'error'
              ? (backoff ?? `${activity?.consecutive_errors ?? 0} checks in a row failed`)
              : (status === 'done' || status === 'missed')
                ? (activity?.spent_detail || (status === 'done' ? 'fired once — it will not run again' : 'not fired'))
                : sourceSummary(row.trigger_source);

            const toggleEnabled = async () => {
              await triggerEnable(row.slug, !row.enabled);
            };

            const pause = async () => {
              await triggerPause(row.slug);
            };

            return (
              <ExtensionRow
                key={row.slug}
                name={row.name}
                useWhen={row.use_when}
                products={row.products}
                modified={row.modified}
                updateAvailable={row.update_available}
                locked={row.system}
                enabled={row.enabled}
                leftEdge={status === 'error'}
                onClick={() => { setOpenSlug(row.slug); setModalOpen(true); }}
                rowExtra={
                  wired.wired ? (
                    <span className="inline-flex w-20 shrink-0 justify-center pr-sm">
                      {row.enabled ? (
                        <Button variant="ghost" size="compact" className="hover:bg-hover hover:text-fg" onClick={(e) => { e.stopPropagation(); return pause(); }}>
                          Pause
                        </Button>
                      ) : (
                        <Button variant="ghost" size="compact" className="hover:bg-hover hover:text-fg" onClick={(e) => { e.stopPropagation(); return toggleEnabled(); }}>
                          Resume
                        </Button>
                      )}
                    </span>
                  ) : (
                    <Tooltip content="not wired to a backend yet">
                      <span className="inline-flex w-20 shrink-0 justify-center pr-sm">
                        <NotWiredButton label={row.enabled ? 'Pause' : 'Resume'} />
                      </span>
                    </Tooltip>
                  )
                }
                stateInWords
                badges={
                  <span className="flex items-center gap-xs font-mono text-label text-fg-faint">
                    <ModeGlyph mode={row.mode} />
                    <Icon size={ICON.micro} strokeWidth={1.5} />
                    <Tooltip content={tipFor}>
                      <span style={state.tone === 'error' ? { color: 'var(--error)' } : undefined}>{state.text}</span>
                    </Tooltip>
                  </span>
                }
              />
            );
          })
        )}
      </ExtensionList>

      <TriggerDetailModal
        slug={openSlug}
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        onEdit={() => openSlug && openEdit(openSlug)}
      />

      <TriggerEditModal
        slug={editSlug}
        open={editOpen}
        onClose={() => setEditOpen(false)}
        onCreated={(slug) => { setOpenSlug(slug); setModalOpen(true); }}
      />
    </Page>
  );
}
