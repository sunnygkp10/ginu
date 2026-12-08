/**
 * Memory is split by the question a person is asking: Notes is what Ginu
 * knows; Sessions is what happened, with the dreamer's housekeeping in its
 * own section underneath rather than interleaved (memory brief 2, D3). The
 * dreamer control stays above both because it changes memory from either
 * context. Queries own detail data; memory_meta remains the pushed signal
 * that invalidates them after a write.
 *
 * The notes column is a list of sentences, not a file tree: titles wrap,
 * every row carries its confirmation date and a chevron, and scopes are
 * section labels (D1, D6, D7). A note sizes to its content — history and the
 * read-only footer sit under the body, never at the bottom of the pane (D2).
 */

import { SideList } from '../../components/SideList';
import { useIsDesktop } from '../../app/useBreakpoint';
import { Page } from '../../components/Page';
import { LoadingLine, Spinner } from '../../components/Loaders';
import { EmptyLine } from '../../components/EmptyState';
import { ChevronRight, Download, Plus, Search } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { connection } from '../../connection/connection';
import { queryClient, useServerQuery } from '../../connection/query';
import { Button } from '../../components/Button';
import { EnableToggle } from '../../extensions/shared/EnableToggle';
import { Segmented } from '../../components/Segmented';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { useLive } from '../../store/live';
import { useExtActivity, useExtensions, useMemoryMeta } from '../../store/slices';
import { useWired } from '../../store/wired';
import { triggerEnable } from '../../extensions/triggers/triggerVerb';
import { whenNext, type TriggerActivity, type TriggerExtensionRow } from '../../extensions/triggers/format';
import { Card } from '../../components/Card';
import { SplitView } from '../../components/SplitView';
import { Pager } from '../../components/Pager';
import { ICON } from '../../components/icons'
import { Divider, ROW_RULE } from '../../components/Divider';
import { Sheet } from '../../components/Sheet';
import MarkdownView from '../../scratchpad/MarkdownView';
import { BRAND } from '../../brand';
import { SearchField } from '../../components/Field';
import './memory.css';

/** The shared `vori-spinner` ring — the one
 *  spinner vocabulary this screen uses on a busy button, so pending never
 *  reads as merely disabled. */
function ButtonSpinner({ label }: { label: string }) {
  return <span className="vori-spinner" role="img" aria-label={label} />;
}

const SCOPE_ORDER = ['about-me', 'conventions', 'decisions', 'products', 'projects'] as const;
const SCOPE_LABELS = { 'about-me': 'About you', conventions: 'Conventions', decisions: 'Decisions', products: 'Products', projects: 'Projects' };
const MEMORY_TABS = ['notes', 'sessions', 'dreamer'] as const;
type MemoryTab = (typeof MEMORY_TABS)[number];
const TAB_STORAGE_KEY = 'vori.memory.tab';
const TAB_LABELS: Record<MemoryTab, string> = { notes: 'Notes', sessions: 'Sessions', dreamer: 'Dreamer' };

function initialTab(): MemoryTab {
  try {
    const stored = sessionStorage.getItem(TAB_STORAGE_KEY);
    return (MEMORY_TABS as readonly string[]).includes(stored ?? '') ? (stored as MemoryTab) : 'notes';
  } catch {
    return 'notes';
  }
}

interface TreeEntry {
  path: string;
  id: string;
  title: string;
  scope: string;
  status: string;
  note_kind: string;
  tags: string[] | null;
  created: string;
  last_confirmed: string;
  confirmations: number;
  source?: NoteProvenance | null;
}

interface NoteProvenance {
  actor?: string;
  ref?: string;
  tool?: string;
  path?: string;
  sha256?: string;
  imported_at?: string;
}

function provenance(value: unknown): NoteProvenance | null {
  if (!value || typeof value !== 'object') return null;
  const p = value as NoteProvenance;
  return p.actor === 'import' ? p : null;
}

interface NoteDetail {
  path: string;
  frontmatter?: Record<string, unknown>;
  body?: string;
  content_hash: string;
  history?: Array<{ commit: string; at: string; actor: string; reason: string }>;
  /** How many notes this note's own import wrote (0 off an old backend
   *  that doesn't send it yet — the revert button just reads "1 note"
   *  rather than the true count until a restart). */
  import_peers?: number;
}

/** One page of `memory.tree`'s topic-scoped browsing (memory screen scale
 *  fix) — `has_more`/`cursor` are absent on a backend old enough to still
 *  ignore `topic`/`limit`/`cursor` and hand back the whole vault, which is
 *  exactly the signal `PagedNotesTab` gates the new UI on (see
 *  `topicsWired` below) rather than trying to sniff it out per response. */
interface TreePage {
  entries: TreeEntry[];
  has_more?: boolean;
  cursor?: string | null;
}

interface TopicCount {
  topic: string;
  count: number;
}

interface TopicsResponse {
  topics: TopicCount[];
  added_this_week: number;
  last_confirmed: string;
}

interface PassRow {
  id: string;
  finished: string;
  verdict: string;
  counts: Record<string, number>;
  attention_items: number;
  status?: 'ok' | 'degraded' | 'failed' | 'cancelled';
  error?: string;
}

/** One memory file a pass's commit touched — the content it now holds,
 *  never the patch that produced it (dreamer readability). */
interface PassChangeFile {
  path: string;
  action: string;
  title: string;
  scope: string;
  body: string;
}

interface PassChange {
  commit: string;
  at: string;
  reason: string;
  summary: string;
  files: PassChangeFile[];
}

interface PassDetail {
  status?: 'ok' | 'degraded' | 'failed' | 'cancelled';
  error?: string;
  verdict: string;
  finished: string;
  attention_items: string[];
  changes: PassChange[];
  proposals: Proposal[];
}

interface Proposal {
  id: string;
  summary: string;
  rationale: string;
}

interface SessionRow {
  session?: string;
  text?: string;
  started?: string;
  at?: string;
  duration_s?: number;
  turns?: number;
  user_turns?: number;
  project?: string;
  has_handover?: boolean;
}

interface TranscriptPage {
  session: string;
  turns: Array<{ who: 'user' | 'vori'; at: string; text: string }>;
  offset: number;
  limit: number;
  has_more: boolean;
  truncated: boolean;
}

/** One line of the dreamer's history: a pass worth reading on its own, or a
 *  run of routine passes that changed nothing, folded into one line (D3). */
type DreamerItem =
  | { kind: 'pass'; stamp: string; row: PassRow }
  | { kind: 'routine'; stamp: string; rows: PassRow[] };

const PANEL_BG = { background: 'var(--bg-raised)' } as const;
const SECTION_LABEL = 'font-mono text-label font-semibold uppercase text-fg-faint';
const ROW_GRID = 'grid w-full gap-2xs py-md text-left md:grid-cols-[64px_1fr_auto] md:items-baseline md:gap-lg md:px-sm';

function dateValue(stamp: string): number {
  const value = Date.parse(stamp);
  return Number.isNaN(value) ? 0 : value;
}

function ago(stamp: string): string {
  const value = dateValue(stamp);
  if (!value) return 'not yet';
  const days = Math.max(0, (Date.now() - value) / 86400000);
  if (days < 1) return 'today';
  if (days < 60) return `${Math.floor(days)}d ago`;
  return `${Math.floor(days / 30)}mo ago`;
}

function calendarDate(stamp: string): string {
  const value = dateValue(stamp);
  if (!value) return 'date unavailable';
  return new Intl.DateTimeFormat(undefined, {
    day: 'numeric', month: 'short', year: 'numeric',
  }).format(value);
}

function timeOfDay(stamp: string): string {
  const value = dateValue(stamp);
  if (!value) return '—';
  return new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit' }).format(value);
}

/** Local calendar day, so "Today" is the person's today, not UTC's. */
function dayKey(stamp: string): string {
  const value = dateValue(stamp);
  if (!value) return '';
  const date = new Date(value);
  return `${date.getFullYear()}-${date.getMonth()}-${date.getDate()}`;
}

function dayHeading(stamp: string, now = new Date()): string {
  const key = dayKey(stamp);
  if (!key) return 'Undated';
  if (key === dayKey(now.toISOString())) return 'Today';
  const yesterday = new Date(now);
  yesterday.setDate(yesterday.getDate() - 1);
  if (key === dayKey(yesterday.toISOString())) return 'Yesterday';
  return calendarDate(stamp);
}

/** Newest first, one heading per calendar day instead of a date on every
 *  row (D4). Items must already be sorted newest first. */
function groupByDay<T>(items: T[], stampOf: (item: T) => string): Array<{ key: string; heading: string; items: T[] }> {
  const groups: Array<{ key: string; heading: string; items: T[] }> = [];
  for (const item of items) {
    const stamp = stampOf(item);
    const key = dayKey(stamp);
    const last = groups[groups.length - 1];
    if (last && last.key === key) last.items.push(item);
    else groups.push({ key, heading: dayHeading(stamp), items: [item] });
  }
  return groups;
}

/** The backend composes "no summary was composed for this session — 92
 *  turns, 32 from the user, project x" when a session ends without one.
 *  That is an absence, and it renders as one (D5), never as prose. */
function sessionSummary(row: SessionRow): { text: string; absent: boolean } {
  const text = (row.text ?? '').trim();
  if (!text || /^no summary was composed/i.test(text)) return { text: 'no summary', absent: true };
  return { text, absent: false };
}

/** How long a session ran, or '' when the server could not say: an unknown
 *  value is left out of the row, not printed as a sentence about itself. */
function sessionDuration(row: SessionRow): string {
  const seconds = Number(row.duration_s);
  if (row.duration_s == null || !Number.isFinite(seconds) || seconds < 0) return '';
  const minutes = Math.max(1, Math.round(seconds / 60));
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  const remainder = minutes % 60;
  return remainder > 0 ? `${hours}h ${remainder}m` : `${hours}h`;
}

function passChanges(row: PassRow): string {
  return Object.entries(row.counts ?? {}).filter(([, count]) => count > 0)
    .map(([name, count]) => `${name} ${count}`).join(' · ');
}

/** Routine: finished cleanly, changed nothing, flagged nothing. Everything
 *  else — a failure, a cancellation, a degraded read, an extraction, an
 *  attention item — is its own line.
 *
 *  `degraded` is here for a specific reason: it means part of the window
 *  never reached the model, so the pass held its read offsets back and
 *  there is material still waiting. That pass writes nothing and queues
 *  nothing, so without this clause it would fold away into "N routine
 *  passes · nothing changed" — which is exactly the silence the status
 *  exists to break. */
function isRoutine(row: PassRow): boolean {
  return row.status !== 'failed' && row.status !== 'cancelled'
    && row.status !== 'degraded'
    && passChanges(row) === '' && !(row.attention_items > 0);
}

/** Per calendar day: every pass worth reading keeps its own line, in time
 *  order, and all of that day's routine passes fold into one line at the
 *  end of the day — "6 routine passes · nothing changed" — however they were
 *  interleaved. Rows must already be sorted newest first. */
export function foldRoutine(rows: PassRow[]): DreamerItem[] {
  const items: DreamerItem[] = [];
  let day = '';
  let fold: Extract<DreamerItem, { kind: 'routine' }> | null = null;
  const flush = () => {
    if (fold && fold.rows.length > 0) items.push(fold);
    fold = null;
  };
  for (const row of rows) {
    const key = dayKey(row.finished);
    if (key !== day) {
      flush();
      day = key;
      // stamped with the day's newest row so groupByDay files it under the
      // same heading as the passes it follows
      fold = { kind: 'routine', stamp: row.finished, rows: [] };
    }
    if (isRoutine(row)) fold!.rows.push(row);
    else items.push({ kind: 'pass', stamp: row.finished, row });
  }
  flush();
  return items;
}

/** The shared wording, off whatever already-aggregated facts the caller
 *  has — a full entries array (legacy path) or the small `memory.topics`
 *  payload (paged path) both reduce to exactly these three numbers. */
function livenessSentence(added: number, latestConfirmation: number, emptyTopics: string[]): string {
  const addedText = `${added || 'no'} ${added === 1 ? 'note' : 'notes'} added this week`;
  const confirmationText = latestConfirmation === 0
    ? 'nothing confirmed yet'
    : Date.now() - latestConfirmation >= 14 * 86400000
      ? 'nothing confirmed in a fortnight'
      : `last confirmed ${ago(new Date(latestConfirmation).toISOString())}`;
  const emptyText = emptyTopics.length === 0
    ? 'every scope has notes'
    : emptyTopics.length === 1
      ? `${emptyTopics[0]} is empty`
      : `${emptyTopics.join(', ')} are empty`;
  return `${addedText} · ${confirmationText} · ${emptyText}.`;
}

function livenessLine(entries: TreeEntry[]): string {
  const active = entries.filter((entry) => entry.status !== 'superseded' && entry.status !== 'dead');
  const weekAgo = Date.now() - 7 * 86400000;
  const added = active.filter((entry) => dateValue(entry.created) >= weekAgo).length;
  const latestConfirmation = Math.max(0, ...active.map((entry) => dateValue(entry.last_confirmed)));
  const empty = SCOPE_ORDER.filter((scope) => !active.some((entry) =>
    entry.scope === scope || entry.scope.startsWith(`${scope}/`)));
  return livenessSentence(added, latestConfirmation, [...empty]);
}

/** The paged path's own liveness line — `memory.topics` already did the
 *  full-vault scan server-side, so this is string formatting only, never
 *  a second fetch of every note. */
function livenessLineFromTopics(topics: TopicsResponse): string {
  const empty = topics.topics.filter((t) => t.count === 0).map((t) => t.topic);
  return livenessSentence(topics.added_this_week, dateValue(topics.last_confirmed), empty);
}

/** One note in the column: the whole title, its confirmation line, and a
 *  chevron that says "this opens" before the row is ever selected. */
function NoteRow({ entry, selected, onSelect }: { entry: TreeEntry; selected: boolean; onSelect: () => void }) {
  return (
    <button
      onClick={onSelect}
      aria-current={selected ? 'true' : undefined}
      className={`memory-note-row group flex w-full items-start gap-sm text-left${selected ? ' vori-selection' : ''}`}
    >
      <span className="min-w-0 flex-1">
        <span className="block text-body leading-snug" style={{ color: selected ? 'var(--fg)' : 'var(--fg-muted)' }}>
          {entry.note_kind === 'assumption' ? '(assumed) ' : ''}
          {provenance(entry.source) && (
            <Download size={ICON.micro} className="mr-2xs inline-block align-[-1px] text-fg-faint" aria-label="imported" />
          )}
          {entry.title}
        </span>
        <span className="mt-2xs block text-body text-fg-muted">
          confirmed {ago(entry.last_confirmed)}{entry.confirmations > 1 ? ` · ${entry.confirmations}×` : ''}
        </span>
      </span>
      <ChevronRight
        size={ICON.inline}
        aria-hidden="true"
        className="mt-2xs shrink-0 transition duration-micro group-hover:text-fg"
        style={{ color: selected ? 'var(--accent)' : 'var(--fg-muted)' }}
      />
    </button>
  );
}

/** Existing tree metadata picks the reading view; existing note queries supply
 * prose. Never choose a superseded/dead note or mistake an assumption for a
 * confirmed fact. Missing confirmation dates fall back only when none exist. */
export function recentNotes(entries: TreeEntry[], limit = 3): TreeEntry[] {
  const active = entries.filter(entry => entry.status !== 'superseded' && entry.status !== 'dead');
  const confirmed = active.filter(entry => entry.confirmations > 0 && dateValue(entry.last_confirmed) > 0);
  return [...(confirmed.length ? confirmed : active)]
    .sort((a, b) => dateValue(b.last_confirmed || b.created) - dateValue(a.last_confirmed || a.created) || a.id.localeCompare(b.id))
    .slice(0, limit);
}


/** Notes as the same dated, one-row-each list Sessions and Dreamer passes use:
 *  grouped under the day each was last confirmed, a title and one muted line,
 *  the open one marked. Opening a note reads it in the split's reader. */
function NoteRows({ entries, selectedId, onRead }: { entries: TreeEntry[]; selectedId: string; onRead: (id: string) => void }) {
  const stampOf = (e: TreeEntry) => e.last_confirmed || e.created || '';
  const groups = useMemo(() => groupByDay(
    [...entries].sort((a, b) => dateValue(stampOf(b)) - dateValue(stampOf(a))), stampOf), [entries]);
  return (
    <>
      {groups.map((group) => (
        <div key={group.key || 'undated'}>
          <DayHeading>{group.heading}</DayHeading>
          {group.items.map((entry) => {
            const scope = SCOPE_LABELS[String(entry.scope ?? '').split('/')[0] as keyof typeof SCOPE_LABELS] || entry.scope || 'Uncategorised';
            const detail = [scope, entry.note_kind === 'assumption' ? '(assumed) — unconfirmed' : entry.confirmations > 0 ? `confirmed ${entry.confirmations}×` : 'not yet confirmed'].join(' · ');
            return (
              <ListRow key={entry.id} data-note-card-id={entry.id} selected={selectedId === entry.id} onClick={() => onRead(entry.id)}>
                <span className="font-mono text-body text-fg-faint">{timeOfDay(stampOf(entry))}</span>
                <span className="flex min-w-0 flex-col gap-3xs">
                  <span className="truncate text-body text-fg">{entry.title || 'Untitled note'}</span>
                  <span className="truncate text-body text-fg-faint">{detail}</span>
                </span>
                <span />
              </ListRow>
            );
          })}
        </div>
      ))}
    </>
  );
}

function RecentNotes({ entries, loading, error, onRead, selectedId = '', pager = null }: {
  selectedId?: string;
  /** the shared `Pager`, when the source pages server-side */
  pager?: React.ReactNode;
  entries: TreeEntry[];
  loading: boolean;
  error: boolean;
  onRead: (id: string) => void;
}) {
  // the paged source already holds exactly one page, newest first; the legacy full-tree source is trimmed here
  const recent = pager ? entries : recentNotes(entries, 20);
  if (loading) return <Card className="memory-reading memory-preview text-body text-fg-muted" role="status">Reading your memory…</Card>;
  if (error) return <Card className="memory-reading memory-preview text-body text-fg-muted" role="status">Memory could not be loaded. Your notes have not been changed.</Card>;
  if (!recent.length) return <EmptyMemoryPanel />;
  return (
    <Card as="section" className="memory-chronology min-w-0" aria-labelledby="memory-recent-heading">
      <div id="memory-recent-heading" className={`pb-sm ${SECTION_LABEL}`}>
        {recent.every(entry => entry.confirmations > 0) ? 'recently confirmed' : 'recent notes'}
      </div>
      <Divider placement="row" />
      <NoteRows entries={recent} selectedId={selectedId} onRead={onRead} />
      {pager}
    </Card>
  );
}

function NotePane({ id, onBack, backLabel = 'back to recent notes', onSelect, onForgot, importPeers: importPeersOverride, initialSection = 'note', embedded = false }: {
  id: string;
  /** shown inside the split reader, which supplies the frame and the close control */
  embedded?: boolean;
  onBack: () => void;
  backLabel?: string;
  onSelect: (id: string) => void;
  onForgot: () => void;
  initialSection?: 'note' | 'history';
  /** The legacy (full-tree) tab already has this counted precisely off
   *  the whole entries list; the paged tab doesn't fetch that list at
   *  all, so it leaves this unset and takes `memory.note`'s own field
   *  instead — absent on an older backend, hence the `?? 1` floor: an
   *  import always has at least the note itself. */
  importPeers?: number;
}) {
  const note = useServerQuery<NoteDetail>('memory.note', { id });
  const importPeers = importPeersOverride ?? note.data?.import_peers ?? 1;
  const lineage = useServerQuery<{ chain: TreeEntry[] }>('memory.note.history', { id });
  const forgetWired = useWired({ acts: ['memory.forget'] });
  const chain = lineage.data?.chain ?? [];
  const fm = note.data?.frontmatter ?? {};
  const isAssumption = fm.kind === 'assumption';
  const imported = provenance(fm.source);
  const importRef = imported?.ref ?? '';
  const revertWired = useWired({ acts: ['onboarding_import_revert'] });
  const [reverting, setReverting] = useState(false);
  const [forgetArmed, setForgetArmed] = useState(false);
  const [forgetting, setForgetting] = useState(false);
  const historyRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    setForgetArmed(false);
    setForgetting(false);
  }, [id]);

  useEffect(() => {
    if (initialSection !== 'history' || !note.data) return;
    historyRef.current?.scrollIntoView({ block: 'start' });
    historyRef.current?.focus({ preventScroll: true });
  }, [id, initialSection, note.data]);

  const forget = () => {
    if (!forgetArmed) {
      setForgetArmed(true);
      return;
    }
    setForgetting(true);
    connection.command('memory.forget', { id }, (ok, why) => {
      setForgetting(false);
      if (!ok) {
        setForgetArmed(false);
        useLive.getState().toast(`couldn't forget this note${why ? ` — ${why}` : ''}`, true);
        return;
      }
      void queryClient.invalidateQueries({
        predicate: (query) => String(query.queryKey[0] ?? '').startsWith('memory.'),
      });
      useLive.getState().toast('note forgotten');
      onForgot();
    });
  };

  return (
    <div className={embedded ? undefined : 'memory-reading memory-note-pane'} style={embedded ? undefined : PANEL_BG}>
      <div className="flex items-start gap-md px-xl py-md text-body">
        {!embedded && <button aria-label={backLabel} onClick={onBack} className="vori-tap-min text-accent-text">←</button>}
        <div className="min-w-0 flex-1">
          <div className="font-semibold leading-snug text-fg">
            {String(fm.title ?? chain.find((entry) => entry.id === id)?.title ?? 'Reading…')}
          </div>
          {note.data && (
            <div className="text-fg-faint">
              created {calendarDate(String(fm.created ?? ''))} · confirmed {Number(fm.confirmations ?? 0)}× · {ago(String(fm.last_confirmed ?? ''))}
            </div>
          )}
        </div>
        {note.data && (
          <div className="whitespace-nowrap text-fg-faint">
            {String(fm.kind ?? '')}{fm.status !== 'active' && ` · ${String(fm.status)}`}
          </div>
        )}
      </div>
<Divider placement="row" />

      {note.isLoading && <div className="px-xl py-lg text-body text-fg-faint">Reading…</div>}
      {note.error != null && (
        <div className="px-xl py-lg text-body text-fg-faint">
          Could not read that note — {String((note.error as Error).message)}
        </div>
      )}

      {note.data && (
        // sized to its content: a four-line note is a short, finished thing,
        // and nothing below it is pushed to the bottom of the viewport (D2)
        <article className="flex flex-col px-xl py-lg">
          {chain.length > 1 && (
            <div className="mb-lg flex flex-col gap-md">
<div className="flex flex-wrap items-baseline gap-x-xs gap-y-2xs text-body">
              <span className={SECTION_LABEL}>lineage</span>
              <span className="text-fg-faint">·</span>
              {chain.map((link, i) => (
                <span key={link.id} className="flex items-baseline gap-xs">
                  {i > 0 && <span className="text-fg-faint">→</span>}
                  <button
                    onClick={() => onSelect(link.id)}
                    className="transition hover:text-fg"
                    style={{ color: link.id === id ? 'var(--fg)' : 'var(--fg-faint)' }}
                  >
                    {link.title}
                  </button>
                </span>
              ))}
            </div>
<Divider placement="row" />
</div>
          )}
          {isAssumption && (
            <div className="pb-md text-body" style={{ color: 'var(--thinking)' }}>
              (assumed) — Ginu inferred this and it is unconfirmed
            </div>
          )}
          {imported && (
            <div className="mb-lg flex flex-col gap-md">
<div className="text-body text-fg-faint">
              <div className="flex items-center gap-xs">
                <Download size={ICON.micro} />
                <span>
                  Imported from {imported.tool || 'another CLI'}
                  {imported.path ? ` · ${imported.path}` : ''}
                  {imported.imported_at ? ` · ${imported.imported_at.slice(0, 10)}` : ''}
                </span>
              </div>
              {importRef !== '' && (
                <Button
                  variant="ghost"
                  className="mt-sm inline-flex items-center gap-sm"
                  disabled={!revertWired.wired || reverting}
                  onClick={() => {
                    setReverting(true);
                    connection.act('onboarding_import_revert', { ref: importRef });
                  }}
                >
                  {reverting && <ButtonSpinner label="reverting" />}
                  {reverting ? 'reverting…' : `Revert this import (${importPeers} ${importPeers === 1 ? 'note' : 'notes'})`}
                </Button>
              )}
              <div className="mt-xs">
                Reverting removes every note this import wrote and restores anything it replaced.
                The source file is never touched, so it can be imported again.
              </div>
            </div>
<Divider placement="row" />
</div>
          )}

          <NoteBody className="max-w-prose" text={note.data.body?.trim() || 'This note has no written body.'} />

          <div ref={historyRef} tabIndex={-1} className="mt-2xl max-w-prose outline-none">
            <Divider placement="row" />
            <div className={`pt-sm ${SECTION_LABEL}`}>
              history
            </div>
            {(note.data.history ?? []).slice(0, 6).map((entry) => (
              <div key={entry.commit} className="text-body text-fg-faint">
                {entry.at.slice(0, 10)} · {entry.actor || '—'} · {entry.reason || 'edit'}
                <span className="ml-sm font-mono">{entry.commit.slice(0, 8)}</span>
              </div>
            ))}
          </div>

          <div className="mt-2xl flex max-w-prose flex-col">
<Divider placement="row" />
<div className="flex flex-col gap-sm pt-md text-body text-fg-faint md:flex-row md:items-center">
            <div className="min-w-0 flex-1">
              <span className="font-semibold text-fg">Editing stays read-only.</span>{' '}
              Typing here could change the file without rebuilding its search embedding. Correct it
              in conversation so the note and index move together.
            </div>
            <Button variant="danger" className="inline-flex items-center gap-sm"
                    disabled={!forgetWired.wired || forgetting} onClick={forget}>
              {forgetting && <ButtonSpinner label="forgetting" />}
              {forgetting ? 'forgetting…' : forgetArmed ? 'Sure? Forget it' : 'Forget note'}
            </Button>
          </div>
<Divider placement="row" />
</div>
        </article>
      )}
    </div>
  );
}

/** What one commit changed, read as prose: an action per file ("Learned",
 *  "Revised", "Superseded", …) and the file's own body as it now reads —
 *  never a unified diff. The backend does the diff-to-content translation
 *  (parsing a patch format in the browser is the wrong layer for it). */
function PassChangeBlock({ change }: { change: PassChange }) {
  return (
    <div className={`flex flex-col gap-md pb-lg last:after:hidden last:pb-0 ${ROW_RULE.below}`}>
      <div className="text-body text-fg-faint">{timeOfDay(change.at)} · {change.summary || change.reason}</div>
      {change.files.map((file) => (
        <div key={file.path} className="max-w-prose">
          <div className="text-subhead font-medium text-fg">
            {file.action} <span className="text-fg-muted">·</span> {file.title}
          </div>
          {file.scope && (
            <div className="text-body text-fg-faint">
              {SCOPE_LABELS[file.scope.split('/')[0] as keyof typeof SCOPE_LABELS] || file.scope}
            </div>
          )}
          <NoteBody className="mt-sm" text={file.body || 'No content.'} />
        </div>
      ))}
    </div>
  );
}

/** A pass, read the way a note is read: full width, prose, no clipping
 *  box. Reuses the note pane's own precedent (`.memory-note-pane`) rather
 *  than drawing a second reading surface for the same job. */
function PassReader({ id, onBack, embedded = false }: { id: string; onBack: () => void; embedded?: boolean }) {
  const detail = useServerQuery<PassDetail>('dreamer.pass', { id });
  const failed = detail.data?.status === 'failed';
  const cancelled = detail.data?.status === 'cancelled';
  const degraded = detail.data?.status === 'degraded';
  // An older server's dreamer.pass has no `changes`/`attention_items` yet
  // (the backend half of this fix needs a restart to take effect) —
  // default rather than dereference so this tab degrades, not crashes.
  const changes = detail.data?.changes ?? [];
  const proposals = detail.data?.proposals ?? [];
  const attentionCount = detail.data?.attention_items?.length ?? 0;

  return (
    <div className={embedded ? undefined : 'memory-reading memory-note-pane'} style={embedded ? undefined : PANEL_BG}>
      <div className="flex items-start gap-md px-xl py-md text-body">
        {!embedded && <button aria-label="back to dreamer passes" onClick={onBack} className="vori-tap-min text-accent-text">←</button>}
        <div className="min-w-0 flex-1">
          <div className="font-semibold leading-snug text-fg">
            {detail.data ? `Pass · ${calendarDate(detail.data.finished)} · ${timeOfDay(detail.data.finished)}` : 'Reading…'}
          </div>
          {detail.data && (
            <div className="text-fg-faint">
              {failed ? 'failed' : cancelled ? 'cancelled before it finished'
                : degraded ? (detail.data.error || 'part of what it read never reached the model — it will be read again')
                  : detail.data.verdict}
              {attentionCount > 0 && ` · ${attentionCount} for your attention`}
            </div>
          )}
        </div>
      </div>
<Divider placement="row" />

      {detail.isLoading && <div className="px-xl py-lg text-body text-fg-faint">Reading…</div>}
      {detail.error != null && (
        <div className="px-xl py-lg text-body text-fg-faint">
          Could not read that pass — {String((detail.error as Error).message)}
        </div>
      )}

      {detail.data && (
        <article className="flex flex-col gap-lg px-xl py-lg">
          {failed && (
            <div className="max-w-prose text-body" style={{ color: 'var(--error)' }}>
              {detail.data.error || 'failed without an error message'}
            </div>
          )}
          {changes.length === 0 && !failed && (
            <div className="text-body text-fg-faint">
              {cancelled ? 'Cancelled before it changed anything.' : 'Nothing changed in this pass.'}
            </div>
          )}
          {changes.map((change) => <PassChangeBlock key={change.commit} change={change} />)}
          {proposals.map((proposal) => (
            <div key={proposal.id} className={`max-w-prose pt-md text-body text-fg-muted ${ROW_RULE.above}`}>
              <span className="text-fg">Flagged, unresolved:</span> {proposal.summary} · {proposal.rationale}
            </div>
          ))}
        </article>
      )}
    </div>
  );
}

/** The one way any note body in Memory is read — a Memory note, a dreamer
 *  change, a session handover, a transcript turn: the shared markdown
 *  renderer at the page's own type roles (NOT `.doc-prose`, whose larger
 *  long-form base made reader text bigger than the rest of Memory — the same
 *  call Conversation makes). Width is the caller's (`className`). */
function NoteBody({ text, className = '' }: { text: string; className?: string }) {
  return <div className={`min-w-0 ${className}`} data-note-body><MarkdownView text={text} reading /></div>;
}

/** The transcript's speaker label: the log stores the engine's internal name. */
function speakerLabel(who: string): string {
  return who === 'vori' ? BRAND.name : who;
}

function SessionDetail({ row }: { row: SessionRow }) {
  const [offset, setOffset] = useState(0);
  const [pendingDir, setPendingDir] = useState<'prev' | 'next' | null>(null);
  const session = row.session ?? '';
  const handover = useServerQuery<{ session: string; text: string; at: string }>(
    'memory.session.handover', { session }, { enabled: Boolean(row.has_handover && session) });
  const transcript = useServerQuery<TranscriptPage>(
    'memory.session.transcript', { session, offset, limit: 20 }, { enabled: Boolean(session) });

  useEffect(() => setOffset(0), [session]);
  useEffect(() => { if (!transcript.isFetching) setPendingDir(null); }, [transcript.isFetching]);

  // the reader's loader: nothing to show until the session's text is in
  if (transcript.isLoading || (row.has_handover && handover.isLoading)) {
    return <div className="px-lg py-lg"><Spinner label="Reading session…" /></div>;
  }

  return (
    <div className="flex flex-col gap-lg px-lg py-lg">
      {row.has_handover && (
        <section className="flex flex-col gap-sm">
          <div className={SECTION_LABEL}>handover note</div>
          {handover.error ? (
            <div className="text-body text-fg-faint">The handover note is no longer available.</div>
          ) : (
            <NoteBody text={handover.data?.text ?? ''} />
          )}
        </section>
      )}

      <section className="flex flex-col gap-md">
        <div className={SECTION_LABEL}>conversation</div>
        {transcript.error ? (
          <div className="text-body text-fg-faint">
            No conversation transcript is available for this session.
          </div>
        ) : (
          <>
            {(transcript.data?.turns ?? []).map((turn, index) => (
              <div key={`${turn.at}-${index}`} className="grid gap-2xs md:grid-cols-[72px_1fr] md:gap-lg">
                <div className="font-mono text-label uppercase text-fg-faint">{speakerLabel(turn.who)}</div>
                <NoteBody text={turn.text} />
              </div>
            ))}
            {transcript.data?.truncated && (
              <div className="text-body text-fg-faint">This page stopped at the safe text limit.</div>
            )}
            <div className="flex items-center gap-sm">
              <Button variant="ghost" size="compact" className="inline-flex items-center gap-xs"
                      disabled={offset === 0 || transcript.isFetching}
                      onClick={() => { setPendingDir('prev'); setOffset(Math.max(0, offset - 20)); }}>
                {pendingDir === 'prev' && <ButtonSpinner label="loading previous page" />}
                Previous page
              </Button>
              <Button
                variant="ghost"
                size="compact"
                className="inline-flex items-center gap-xs"
                disabled={!transcript.data?.has_more || transcript.isFetching}
                onClick={() => {
                  setPendingDir('next');
                  setOffset(offset + (transcript.data?.turns.length ?? 20));
                }}
              >
                {pendingDir === 'next' && <ButtonSpinner label="loading next page" />}
                Next page
              </Button>
            </div>
          </>
        )}
      </section>
    </div>
  );
}

function DayHeading({ children }: { children: React.ReactNode }) {
  return <h3 className={`memory-day-heading ${SECTION_LABEL}`}>{children}</h3>;
}

/** One row of a Memory list (Dreamer passes, Sessions): a full-width button on
 *  the shared row grid, a rule beneath, the accent selection when it is the one
 *  open in the reader. The children are the grid's cells. */
function ListRow({ selected = false, onClick, children, ...rest }: {
  selected?: boolean; onClick: () => void; children: React.ReactNode;
} & Omit<React.HTMLAttributes<HTMLElement>, 'onClick' | 'children'>) {
  return (
    <article {...rest}>
      <button
        className={`${ROW_GRID} transition duration-micro hover:bg-hover ${selected ? 'vori-selection' : ''}`}
        aria-current={selected ? 'true' : undefined}
        onClick={onClick}
      >
        {children}
      </button>
      <Divider placement="row" />
    </article>
  );
}

function SessionsList({ sessions, selected, onSelect }: {
  sessions: SessionRow[]; selected: string; onSelect: (key: string) => void;
}) {
  const groups = useMemo(() => groupByDay(
    [...sessions].sort((a, b) => dateValue(b.started || b.at || '') - dateValue(a.started || a.at || '')),
    (row) => row.started || row.at || '',
  ), [sessions]);

  if (sessions.length === 0) {
    return <div className="py-md text-body text-fg-faint">No finished sessions in the last 30 days.</div>;
  }

  return (
    <>
      {groups.map((group) => (
        <div key={group.key || 'undated'}>
          <DayHeading>{group.heading}</DayHeading>
          {group.items.map((row) => {
            const key = sessionKey(row);
            const summary = sessionSummary(row);
            const turns = Number(row.turns ?? 0);
            const detail = [sessionDuration(row), row.project, `${row.has_handover ? 'Handover · ' : ''}${turns} ${turns === 1 ? 'turn' : 'turns'}`].filter(Boolean).join(' · ');
            return (
              <ListRow key={key} data-session-id={row.session || undefined} className="memory-session-card"
                       selected={selected === key} onClick={() => onSelect(key)}>
                <span className="font-mono text-body text-fg-faint">{timeOfDay(row.started || row.at || '')}</span>
                <span className="flex min-w-0 flex-col gap-3xs">
                  <span className="truncate text-body" style={{ color: summary.absent ? 'var(--fg-faint)' : 'var(--fg)' }}>{summary.text}</span>
                  <span className="truncate text-body text-fg-faint">{detail}</span>
                </span>
                <span />
              </ListRow>
            );
          })}
        </div>
      ))}
    </>
  );
}

function sessionKey(row: SessionRow): string {
  return `session:${row.session || `${row.started ?? ''}:${row.at ?? ''}`}`;
}

function DreamerHistory({ passes, onOpen, selected = '' }: { passes: PassRow[]; onOpen: (id: string) => void; selected?: string }) {
  const groups = useMemo(() => groupByDay(
    foldRoutine([...passes].sort((a, b) => dateValue(b.finished) - dateValue(a.finished))),
    (item) => item.stamp,
  ), [passes]);

  if (passes.length === 0) {
    return <div className="py-md text-body text-fg-faint">The dreamer has not run yet.</div>;
  }

  return (
    <>
      {groups.map((group) => (
        <div key={group.key || 'undated'}>
          <DayHeading>{group.heading}</DayHeading>
          {group.items.map((item) => {
            if (item.kind === 'routine') {
              const n = item.rows.length;
              return (
                <div key={`routine:${item.rows[0].id}`}>
<div className={ROW_GRID}>
                  <span className="font-mono text-body text-fg-faint">{n === 1 ? timeOfDay(item.rows[0].finished) : `${n}×`}</span>
                  <span className="text-body text-fg-faint">
                    {n === 1 ? 'One routine pass' : `${n} routine passes`} · nothing changed
                  </span>
                  <span />
                </div>
                <Divider placement="row" />
                </div>
              );
            }
            const row = item.row;
            const key = `pass:${row.id}`;
            const failed = row.status === 'failed';
            const cancelled = row.status === 'cancelled';
            const degraded = row.status === 'degraded';
            const changes = passChanges(row);
            return (
              <ListRow key={key} selected={selected === row.id} onClick={() => onOpen(row.id)}>
                <span className="font-mono text-body text-fg-faint">{timeOfDay(row.finished)}</span>
                  <span className="text-body" style={{ color: failed ? 'var(--error)' : 'var(--fg)' }}>
                    {failed
                      ? (row.error || 'failed without an error message')
                      : cancelled ? 'cancelled before it finished'
                        : degraded
                          ? (row.error || 'part of what it read never reached the model')
                          : changes || 'nothing changed'}
                    {!failed && row.attention_items > 0 && ` · ${row.attention_items} for your attention`}
                  </span>
                  {/* a verdict that reads the same on every row says nothing: only the
                      pass that needs a person is marked, and the row opens it */}
                  <span className="text-body"
                        style={{ color: failed ? 'var(--error)' : row.verdict === 'wants-a-look' ? 'var(--accent-text)' : 'var(--fg-faint)' }}>
                    {failed ? 'failed' : cancelled ? 'cancelled'
                      : degraded ? 'read again next pass' : row.verdict === 'wants-a-look' ? 'Needs review' : ''}
                  </span>
              </ListRow>
            );
          })}
        </div>
      ))}
    </>
  );
}

//  matches SessionDetail's transcript page size (:limit=20), scaled up
//  by the same 20 each time "Load more" is pressed, capped at
//  SessionsParams' own le=100 (memory/handlers.py) so the list can
//  never grow unbounded even if it is pressed repeatedly.
const SESSIONS_PAGE = 20;

function SessionsPanel({ focus, onFocusClose }: { focus: string | null; onFocusClose: () => void }) {
  const [page, setPage] = useState(1);
  const [rows, setRows] = useState<SessionRow[]>([]);
  const [hasMore, setHasMore] = useState(false);
  // only the page asked for is fetched: `offset` skips the newer pages server-side
  const sessions = useServerQuery<{ sessions: SessionRow[]; has_more?: boolean; total?: number }>(
    'memory.sessions', { n: SESSIONS_PAGE, offset: (page - 1) * SESSIONS_PAGE, days: 30 });
  const total = sessions.data?.total;
  const sessionsSignature = sessions.data
    ? `${(sessions.data.sessions ?? []).map((row) => [row.session, row.at, row.text, row.turns, row.duration_s].join(':')).join('|')}|${sessions.data.has_more ?? ''}|${total ?? ''}`
    : '';

  useEffect(() => {
    if (!sessions.data) return;
    setRows(sessions.data.sessions ?? []);
    setHasMore(sessions.data.has_more ?? false);
    // the signature prevents test doubles that allocate a response per render from retriggering this
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionsSignature]);

  // a search jump names one session: walk the pages until it turns up (or they run out)
  useEffect(() => {
    if (focus && !sessions.isFetching && sessions.data && hasMore && !rows.some((r) => r.session === focus)) setPage((p) => p + 1);
  }, [focus, hasMore, rows, sessions.isFetching, sessions.data]);
  // the chosen session; the reader keeps the last row on screen while it slides closed
  const [selected, setSelected] = useState('');
  const lastRow = useRef<SessionRow | null>(null);
  // paging replaces `rows`, but the open session stays open: fall back to the row the reader already holds
  const found = rows.find((r) => sessionKey(r) === selected) ?? null;
  if (found) lastRow.current = found;
  const selectedRow = found ?? (selected ? lastRow.current : null);
  const readerRow = selectedRow ?? lastRow.current;
  const closeReader = () => { setSelected(''); if (focus) onFocusClose(); };
  // a search hit names a session: open it in the reader
  useEffect(() => {
    if (!focus) return;
    const row = rows.find((r) => r.session === focus);
    if (row) setSelected(sessionKey(row));
  }, [focus, rows]);
  const focusMissing = Boolean(focus) && !sessions.isLoading && !sessions.isFetching && !hasMore && !rows.some((r) => r.session === focus);

  if (sessions.isLoading && rows.length === 0) {
    return <div className="py-3xl text-body text-fg-faint">Reading recent sessions…</div>;
  }

  if (rows.length === 0 && page === 1) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center gap-md px-2xl py-3xl text-center">
        <h2 className="text-subhead font-semibold text-fg">Nothing has happened here yet</h2>
        <p className="max-w-md text-body text-fg-muted">
          Finished conversations will appear here with their summaries.
        </p>
      </div>
    );
  }

  return (
    <SplitView
      className="memory-full-frame md:h-full"
      open={Boolean(selectedRow)}
      onClose={closeReader}
      label="session"
      title={readerRow ? [timeOfDay(readerRow.started || readerRow.at || ''), sessionDuration(readerRow), readerRow.project].filter(Boolean).join(' · ') : ''}
      reader={readerRow ? <SessionDetail key={sessionKey(readerRow)} row={readerRow} /> : null}
      list={
      <Card as="section" className="memory-chronology min-w-0" aria-labelledby="memory-sessions-label">
        <div id="memory-sessions-label" className={`pb-sm ${SECTION_LABEL}`}>
          sessions
        </div>
        <Divider placement="row" />
        {focusMissing && (
          <div role="alert" className="flex items-center gap-md py-sm text-body text-fg-muted">
            <span>That session isn't among the last 30 days of finished sessions.</span>
            <Button variant="ghost" size="compact" onClick={onFocusClose}>Dismiss</Button>
          </div>
        )}
        <SessionsList sessions={rows} selected={selected}
                      onSelect={(key) => { if (focus) onFocusClose(); setSelected(key === selected ? '' : key); }} />
        <Pager
          page={page}
          pageCount={total !== undefined ? Math.max(1, Math.ceil(total / SESSIONS_PAGE)) : undefined}
          hasNext={total !== undefined && page * SESSIONS_PAGE < total}
          pending={sessions.isFetching}
          onPrev={() => setPage((p) => Math.max(1, p - 1))}
          onNext={() => setPage((p) => p + 1)}
        />
      </Card>
      }
    />
  );
}

const DREAMER_PASSES_PAGE = 20;

/** The dreamer's own two triggers (`memory-pass`, `memory-catch-up` —
 *  vori/memory/dreamer/triggers.py), read off the SAME `extensions`/
 *  `ext_activity` slices the Triggers screen already draws from rather
 *  than a new memory query — the definitions, on/off state, and last/
 *  next-fired facts all already exist there. `triggerEnable` is that
 *  screen's own write door (task 40's `trigger_verb`), so toggling one
 *  here is the one control this panel can honestly offer: the backend
 *  has no notion yet of "turn the dreamer off" as a single switch, or of
 *  changing the idle threshold from the browser — see the memorypage
 *  handover for that as a proposal, not something faked here. */
function DreamerConfigPanel() {
  const wired = useWired({ slices: ['extensions', 'ext_activity'] });
  const toggleWired = useWired({ acts: ['trigger_verb'] });
  const triggers = useExtensions((s) => s.data.triggers) as TriggerExtensionRow[];
  const activity = useExtActivity((s) => s.data.triggers) as TriggerActivity[];
  const [pending, setPending] = useState('');
  const meta = useMemoryMeta((s) => s.data);
  const lastPass = (meta.dreamer?.recent as PassRow[] | undefined)?.[0];

  const dreamerTriggers = (triggers ?? []).filter((t) => t?.action?.verb === 'ext memory dream');
  const activityBySlug = new Map((activity ?? []).map((a) => [a.slug, a] as const));

  const toggle = async (slug: string, next: boolean) => {
    setPending(slug);
    const res = await triggerEnable(slug, next);
    setPending('');
    if (!res.ok) useLive.getState().toast(`couldn't change that — ${res.message}`, true);
  };

  return (
    <div className="flex flex-col gap-md">
      <div className={SECTION_LABEL}>how it runs</div>
      <div className="text-body text-fg-faint">
        Manual — the Run now button above, any time.
        {lastPass?.finished && ` Last pass ${ago(lastPass.finished)}${lastPass.verdict === 'wants-a-look' ? ', needs review' : ''}.`}
      </div>
      {!wired.wired ? (
        <div className="text-body text-fg-faint">Automatic triggers aren't available from this server.</div>
      ) : dreamerTriggers.length === 0 ? (
        <EmptyLine>No automatic trigger is seeded yet</EmptyLine>
      ) : dreamerTriggers.map((t) => {
        const act = activityBySlug.get(t.slug);
        const busy = pending === t.slug;
        return (
          <div key={t.slug} className="flex flex-col gap-xs rounded-sm border border-edge bg-sunken px-md py-sm">
            <div className="flex items-center justify-between gap-sm">
              <span className="text-body font-medium text-fg">{t.name}</span>
              <EnableToggle
                enabled={t.enabled} pending={busy} disabled={!toggleWired.wired || busy}
                label={`${t.name} runs automatically`}
                onToggle={(next) => toggle(t.slug, next)}
              />
            </div>
            <div className="text-body text-fg-faint">{t.use_when}</div>
            {t.enabled && (
              <div className="text-body text-fg-faint">
                {whenNext(t.trigger_source, act)}
                {act?.last_fired_at ? ` · last checked ${ago(new Date(act.last_fired_at * 1000).toISOString())}` : ''}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

function DreamerPanel() {
  // one cursor per page visited: previous pops, next pushes the cursor the server handed back
  const [stack, setStack] = useState<Array<string | undefined>>([undefined]);
  const before = stack[stack.length - 1];
  const [passes, setPasses] = useState<PassRow[]>([]);
  const passesQuery = useServerQuery<{ passes: PassRow[]; has_more?: boolean; cursor?: string | null; total?: number }>(
    'dreamer.passes', { limit: DREAMER_PASSES_PAGE, before });
  const [selectedPass, setSelectedPass] = useState('');
  const lastPass = useRef('');
  if (selectedPass) lastPass.current = selectedPass;
  const [notice, setNotice] = useState('');
  // A content signature, not `passesQuery.data` itself: `useServerQuery`
  // is a thin wrapper over TanStack Query, which only hands back a new
  // object when the fetch actually changed — but relying on that alone
  // bit a test double that (correctly, per its own contract) builds a
  // fresh object every render. Keying the effect off *what the page
  // actually says* rather than its identity is correct either way.
  const passesSignature = passesQuery.data
    ? `${(passesQuery.data.passes ?? []).map((p) => p.id).join(',')}|${passesQuery.data.cursor ?? ''}`
    : '';

  useEffect(() => {
    if (!passesQuery.data) return;
    const got = passesQuery.data.passes ?? [];
    setPasses(got);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [passesSignature, before]);
  // A refused cursor (the pass rolled out of the log) restarts from the
  // newest page, with a notice, never from a silent default.
  useEffect(() => {
    if (passesQuery.error && before !== undefined) {
      setStack([undefined]);
      setNotice('The list changed, so it was reloaded from the top.');
    }
  }, [passesQuery.error, before]);

  if (passesQuery.isLoading && passes.length === 0) {
    return <div className="py-3xl text-body text-fg-faint">Reading the dreamer's history…</div>;
  }

  // An older backend's `dreamer.passes` has no `has_more` yet — a full
  // page back is the same fallback signal `SessionsPanel` already uses.
  const hasMore = passesQuery.data?.has_more ?? (passes.length > 0 && passes.length % DREAMER_PASSES_PAGE === 0);

  return (
    <div className="memory-full-frame flex w-full flex-col gap-2xl md:min-h-0 md:flex-1 md:flex-row">
      <div className="w-full shrink-0 md:h-full md:w-[280px] md:overflow-y-auto">
        <DreamerConfigPanel />
      </div>
      <SplitView
        className="min-w-0 flex-1 md:h-full"
        open={Boolean(selectedPass)}
        onClose={() => setSelectedPass('')}
        label="pass"
        title="Dreamer pass"
        reader={lastPass.current ? <PassReader key={lastPass.current} id={lastPass.current} embedded onBack={() => setSelectedPass('')} /> : null}
        list={
      <Card as="section" className="memory-chronology min-w-0" aria-labelledby="memory-dreamer-label">
        <div id="memory-dreamer-label" className={`pb-sm ${SECTION_LABEL}`}>
          dreamer passes
        </div>
        <Divider placement="row" />
        {notice && <div className="pt-sm text-body text-fg-muted" role="status">{notice}</div>}
        <DreamerHistory passes={passes} onOpen={(id) => setSelectedPass(id === selectedPass ? '' : id)} selected={selectedPass} />
        <Pager
          page={stack.length}
          pageCount={passesQuery.data?.total ? Math.max(1, Math.ceil(passesQuery.data.total / DREAMER_PASSES_PAGE)) : hasMore ? undefined : stack.length}
          hasNext={hasMore && Boolean(passesQuery.data?.cursor ?? passes[passes.length - 1]?.id)}
          pending={passesQuery.isFetching}
          onPrev={() => { setNotice(''); setStack((st) => st.slice(0, -1)); }}
          onNext={() => { setNotice(''); setStack((st) => [...st, passesQuery.data?.cursor ?? passes[passes.length - 1]?.id]); }}
        />
      </Card>
        }
      />
    </div>
  );
}

function EmptyMemoryPanel() {
  return (
    <Card className="memory-reading memory-preview flex flex-col gap-md" style={PANEL_BG}>
      <h2 className="text-subhead font-semibold text-fg">Nothing here yet</h2>
      <p className="max-w-sm text-body text-fg-muted">
        Memory is what Ginu has learned about you and your work, kept as plain files in a git-backed vault.
      </p>
      <p className="max-w-sm text-body text-fg-muted">
        Two things write to it. <span className="text-fg">You</span>, by saying &quot;remember that…&quot;
        in conversation. And <span className="text-fg">the dreamer</span>, which reads session logs
        and pulls out the conventions you have been following.
      </p>
      <p className="max-w-sm text-body text-fg-muted">
        Run a pass above, or just say something worth keeping. Notes will appear under the scopes on the left.
      </p>
    </Card>
  );
}

/** The three-ish real stages a pass goes through (runner.py's own
 *  `current.stage` values), restated as what a person would want to
 *  read. `extraction` is named honestly as the slow one — it is a run of
 *  `claude -p` subprocess calls, one per excerpt of unread log, and on a
 *  vault that has gone a while without a pass that can run for several
 *  minutes with nothing yet committed. Before this, the control had no
 *  visibility into that gap at all and just kept showing "idle". */
function dreamerStageLabel(stage: string): string {
  if (!stage) return 'starting…';
  if (stage === 'consolidation') return 'checking for near-duplicates';
  if (stage === 'extraction') return 'reading what changed — the slow part, a model call per excerpt';
  if (stage === 'cli-sources') return 'reading the allow-listed files your other assistants keep';
  if (stage === 'hygiene') return 'tidying up';
  if (stage.startsWith('chore:')) return `double-checking ${stage.slice('chore:'.length)}`;
  return stage;
}

function DreamerControl() {
  const meta = useMemoryMeta((state) => state.data);
  const runWired = useWired({ acts: ['dreamer.run'] });
  const cancelWired = useWired({ acts: ['dreamer.cancel'] });
  const [runArmed, setRunArmed] = useState(false);
  // The gap this closes: `dreamer.run`'s ack can land well before the
  // push that says `status: running` does (the push rides the same
  // relay frame today, but a slow client or an old backend without the
  // on_change fix could still show a beat of stale "idle" otherwise).
  // `starting` covers that window so the control never flickers back to
  // idle between "Sure? Run it" and the first real status push.
  const [starting, setStarting] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const dreamer = meta.dreamer ?? {};
  const running = dreamer.status === 'running';
  const pending = starting || running;
  const failed = dreamer.status === 'failed';
  const lastPass = dreamer.recent?.[0] as PassRow | undefined;
  const lastError = lastPass?.error;
  // The dreamer runs on a trigger the engine polls, not a continuous
  // loop — it is idle almost all the time (dreamer/triggers.py). These
  // sentences are the trigger definitions' own honest "when", written
  // with the real configured minutes, not a number restated here.
  const whenSentences = (dreamer.scheduled ?? []).map((entry) => entry.use_when).filter(Boolean);
  const lastRanText = lastPass?.finished ? `Last ran ${ago(lastPass.finished)}` : 'Has not run yet';

  useEffect(() => { if (running) setStarting(false); }, [running]);
  useEffect(() => {
    if (!starting) return undefined;
    const t = setTimeout(() => setStarting(false), 8000);
    return () => clearTimeout(t);
  }, [starting]);

  return (
    <div className="flex flex-col gap-sm">
      {failed && !pending && (
        <Sheet level="raised" className="px-md py-sm text-body" style={{ color: 'var(--error)' }}>
          The last dreamer pass failed{lastError ? ` — ${lastError}` : ''}
        </Sheet>
      )}
      <Sheet level="raised" className="flex flex-col gap-md px-md py-md md:flex-row md:items-center">
        <div className="min-w-0 flex-1">
          <div className={SECTION_LABEL}>the dreamer</div>
          <div className="flex items-baseline gap-sm text-body text-fg-muted">
            {pending && (
              <span aria-hidden className="vori-task-pulse mt-2xs h-1.5 w-1.5 shrink-0 self-center rounded-pill"
                    style={{ background: 'var(--thinking)' }} />
            )}
            <span>
              {pending
                ? dreamerStageLabel(dreamer.current?.stage ?? '')
                : `${lastRanText}. Idle the rest of the time — it wakes on a quiet session or at startup, not continuously.`}
              {!pending && (
                <span className="text-fg-faint">
                  {whenSentences.length > 0
                    ? ` It runs when ${whenSentences.join(', or when ')}.`
                    : ' No dreamer trigger is enabled — it only runs when you ask.'}
                </span>
              )}
            </span>
          </div>
        </div>
        <div className="flex items-center gap-sm">
          <Button
            variant="secondary"
            className="inline-flex items-center gap-sm"
            disabled={!runWired.wired || pending}
            onClick={() => {
              if (!runArmed) {
                setRunArmed(true);
                return;
              }
              setRunArmed(false);
              setStarting(true);
              connection.command('dreamer.run', { confirm: true }, (ok) => {
                if (!ok) setStarting(false);
              });
            }}
          >
            {pending && <ButtonSpinner label="running" />}
            {pending ? 'running…' : runArmed ? 'Sure? Run it' : 'Run now'}
          </Button>
          {running && dreamer.current?.pass_id && (
            <Button
              variant="ghost"
              className="inline-flex items-center gap-sm"
              disabled={!cancelWired.wired || cancelling}
              onClick={() => {
                setCancelling(true);
                connection.command('dreamer.cancel', { pass_id: dreamer.current!.pass_id },
                  () => setCancelling(false));
              }}
            >
              {cancelling && <ButtonSpinner label="cancelling" />}
              Cancel
            </Button>
          )}
        </div>
      </Sheet>
    </div>
  );
}

/** The Notes tab's one quiet pointer at the dreamer: when it last tidied, and
 *  a way to its tab, where Run now and the history live. */
function TidiedLink({ onOpen }: { onOpen: () => void }) {
  const meta = useMemoryMeta((state) => state.data);
  const lastPass = meta.dreamer?.recent?.[0] as PassRow | undefined;
  return (
    <Button variant="ghost" size="compact" onClick={onOpen}>
      {lastPass?.finished ? `Last tidied ${ago(lastPass.finished)}` : 'Dreamer'}
    </Button>
  );
}

/** Pre-paging behaviour, unchanged — every note fetched in one
 *  `memory.tree` call, scopes expanded inline in the left column. Kept
 *  verbatim as the fallback for a backend that doesn't yet serve
 *  `memory.topics`/`memory.recent` (`NotesTab`'s own gate below): it
 *  ignores `memory.tree`'s new `topic`/`limit`/`cursor` params exactly
 *  the way an untouched pydantic model does, so this is also the honest
 *  behaviour on that backend, not a worse imitation of the new one. */
function LegacyNotesTab({ onOpenDreamer }: { onOpenDreamer: () => void }) {
  const tree = useServerQuery<{ entries: TreeEntry[] }>('memory.tree');
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const [selected, setSelected] = useState('');
  const lastNote = useRef('');
  if (selected) lastNote.current = selected;
  const [selectedSection, setSelectedSection] = useState<'note' | 'history'>('note');
  const [query, setQuery] = useState('');
  const search = useServerQuery<{ hits: TreeEntry[] }>(
    'memory.search', { text: query.trim() }, { enabled: query.trim().length > 1 });
  const selectNote = (id: string) => {
    setSelectedSection('note');
    setSelected(id);
  };

  const groups = useMemo(() => {
    const out: Record<string, TreeEntry[]> = {};
    for (const entry of tree.data?.entries ?? []) {
      if (entry.status === 'superseded' || entry.status === 'dead') continue;
      (out[entry.scope] ??= []).push(entry);
    }
    return out;
  }, [tree.data]);

  const importPeers = useMemo(() => {
    const entries = tree.data?.entries ?? [];
    const selectedEntry = entries.find((entry) => entry.id === selected);
    const ref = provenance(selectedEntry?.source)?.ref;
    if (!ref) return 0;
    return entries.filter((entry) => provenance(entry.source)?.ref === ref).length;
  }, [tree.data, selected]);

  useEffect(() => {
    if (selected && tree.data && !tree.data.entries.some((entry) => entry.id === selected)) {
      setSelected('');
    }
  }, [tree.data, selected]);

  return (
    <div className="flex h-full min-h-0 flex-col gap-md">
      <div className="flex flex-wrap items-center justify-between gap-x-md text-body text-fg-faint">
        <span>{livenessLine(tree.data?.entries ?? [])}</span>
        <TidiedLink onOpen={onOpenDreamer} />
      </div>
      <div className="memory-workspace">
        <div className={`memory-library ${selected ? 'memory-library-selected' : ''}`}>
          <SearchField
            leading={<Search size={ICON.inline} strokeWidth={1.5} />}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="search memory"
            aria-label="search memory"
          />
          {query.trim().length > 1 ? (
            <div className="memory-scope-list">
              {(search.data?.hits ?? []).map((hit) => (
                <NoteRow
                  key={hit.id}
                  entry={hit}
                  selected={selected === hit.id}
                  onSelect={() => { selectNote(hit.id); setQuery(''); }}
                />
              ))}
              {search.data && !search.data.hits.length && (
                <EmptyLine className="px-sm py-2xs">No matches</EmptyLine>
              )}
            </div>
          ) : (
            <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
              {tree.isLoading && <LoadingLine>Loading the list…</LoadingLine>}
              {SCOPE_ORDER.map((scope) => {
                const matches = Object.entries(groups)
                  .filter(([group]) => group === scope || group.startsWith(`${scope}/`))
                  .sort(([a], [b]) => a.localeCompare(b));
                const count = matches.reduce((total, [, entries]) => total + entries.length, 0);
                const isOpen = count > 0 && (open[scope] ?? true);
                return (
                  <section key={scope} className="memory-scope">
                    <button
                      disabled={count === 0}
                      aria-expanded={count > 0 ? isOpen : undefined}
                      onClick={() => setOpen((value) => ({ ...value, [scope]: !isOpen }))}
                      className="memory-scope-heading text-subhead font-medium"
                    >
                      <span className="w-3 shrink-0">{count > 0 ? (isOpen ? '▾' : '▸') : '·'}</span>
                      <span>{SCOPE_LABELS[scope]}</span>
                      <span className="memory-scope-count text-body text-fg-muted">{count}</span>
                    </button>
                    {isOpen && matches.map(([group, entries]) => (
                      <div key={group}>
                        {group !== scope && (
                          <div className={`py-xs pl-md text-body text-fg-faint ${ROW_RULE.below}`}>{group.slice(scope.length + 1)}</div>
                        )}
                        {entries.map((entry) => (
                          <NoteRow
                            key={entry.id}
                            entry={entry}
                            selected={selected === entry.id}
                            onSelect={() => selectNote(entry.id)}
                          />
                        ))}
                      </div>
                    ))}
                  </section>
                );
              })}
            </div>
          )}
          <div className="flex items-start gap-sm text-body text-fg-faint">
            <Plus size={ICON.micro} className="mt-2xs shrink-0" />
            <span>Say “remember that…” or “that’s wrong…” — conversation writes; this page reads and prunes.</span>
          </div>
        </div>

        {selected ? (
          <NotePane
            id={selected}
            onBack={() => setSelected('')}
            onSelect={selectNote}
            onForgot={() => {
              setSelected('');
              void tree.refetch();
            }}
            importPeers={importPeers}
            initialSection={selectedSection}
          />
        ) : (
          <RecentNotes
            selectedId={selected}
            entries={tree.data?.entries ?? []}
            loading={tree.isLoading}
            error={Boolean(tree.error)}
            onRead={(id) => { setSelectedSection('note'); setSelected(id); }}
          />
        )}
      </div>
    </div>
  );
}

function topicLabel(topic: string): string {
  return SCOPE_LABELS[topic as keyof typeof SCOPE_LABELS] ?? topic;
}

const TOPIC_NOTES_PAGE = 20;
const RECENT_NOTES_PAGE = 20;
const RECENT_TOPIC = 'recent';

/** newest-confirmed-first, prefix-matched, active only — the exact rule
 *  `memory/handlers.py::_sort_by_recency`/`_topic_of`/`_is_active` apply
 *  server-side. Re-applied here too so a topic's list is correct even
 *  against a backend that ignores `topic` and hands back everything
 *  (belt and suspenders, not the primary defence — `NotesTab` below
 *  gates the whole paged UI on a wired check instead of relying on this
 *  alone to paper over an unpaged reply). */
function filterTopic(entries: TreeEntry[], topic: string): TreeEntry[] {
  return entries.filter((e) => e.status !== 'superseded' && e.status !== 'dead'
    && (e.scope === topic || e.scope.startsWith(`${topic}/`)));
}

/** The main pane's paged view of one topic — `memory.tree`'s own
 *  `topic`/`limit`/`cursor` contract (memory screen scale fix): each
 *  "Load more" fetches exactly one more page and appends, so opening a
 *  topic with hundreds of notes never pulls more than 20 at a time. */
function TopicNotes({ topic, total, onRead, selectedId = '' }: {
  selectedId?: string;
  /** how many notes the topic holds (from `memory.topics`), so the pager can say "of M" */
  total?: number;
  topic: string;
  onRead: (id: string) => void;
}) {
  // one cursor per page visited, for this topic only
  const [req, setReq] = useState<{ topic: string; stack: Array<string | undefined> }>({ topic, stack: [undefined] });
  const stack = req.topic === topic ? req.stack : [undefined];
  const [entries, setEntries] = useState<TreeEntry[]>([]);
  const [displayedTopic, setDisplayedTopic] = useState(topic);
  const [hasMore, setHasMore] = useState(false);
  const [nextCursor, setNextCursor] = useState<string | undefined>(undefined);
  const [notice, setNotice] = useState('');
  const requestCursor = stack[stack.length - 1];
  const page = useServerQuery<TreePage>('memory.tree', { topic, limit: TOPIC_NOTES_PAGE, cursor: requestCursor });
  // See `DreamerPanel`'s own `passesSignature` for why this is a content
  // signature rather than `page.data` itself.
  const pageSignature = page.data
    ? `${topic}|${(page.data.entries ?? []).map((e) => e.id).join(',')}|${page.data.cursor ?? ''}|${page.data.has_more ?? ''}`
    : '';

  useEffect(() => {
    setReq({ topic, stack: [undefined] });
    setNotice('');
  }, [topic]);
  useEffect(() => {
    if (!page.data) return;
    const filtered = filterTopic(page.data.entries ?? [], topic);
    setEntries(filtered);
    setDisplayedTopic(topic);
    setHasMore(page.data.has_more ?? false);
    setNextCursor(page.data.cursor ?? undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pageSignature, requestCursor]);
  // The server refuses a cursor whose note is gone (forgotten between
  // pages) rather than restarting the topic: start over from the first
  // page, and say so.
  useEffect(() => {
    if (page.error && requestCursor !== undefined) {
      setReq({ topic, stack: [undefined] });
      setNotice('The list changed, so it was reloaded from the top.');
    }
  }, [page.error, requestCursor, topic]);

  if (page.isLoading && entries.length === 0) {
    return <Card className="memory-reading memory-preview text-body text-fg-muted" role="status">Reading {topicLabel(topic).toLowerCase()}…</Card>;
  }
  if (page.error && entries.length === 0) {
    return <Card className="memory-reading memory-preview text-body text-fg-muted" role="status">Memory could not be loaded. Your notes have not been changed.</Card>;
  }

  return (
    <Card as="section" className="memory-chronology min-w-0" aria-labelledby="memory-topic-heading" aria-busy={displayedTopic !== topic || undefined}>
      <div id="memory-topic-heading" className={`pb-sm ${SECTION_LABEL}`}>{topicLabel(displayedTopic).toLowerCase()}</div>
      <Divider placement="row" />
      {notice && <div className="pt-sm text-body text-fg-muted" role="status">{notice}</div>}
      {entries.length === 0 ? (
        <EmptyLine>Nothing here yet</EmptyLine>
      ) : (
        <NoteRows entries={entries} selectedId={selectedId} onRead={onRead} />
      )}
      <Pager
        page={stack.length}
        pageCount={total ? Math.max(1, Math.ceil(total / TOPIC_NOTES_PAGE)) : hasMore ? undefined : stack.length}
        hasNext={hasMore && nextCursor !== undefined}
        pending={page.isFetching}
        onPrev={() => { setNotice(''); setReq({ topic, stack: stack.slice(0, -1) }); }}
        onNext={() => { setNotice(''); setReq({ topic, stack: [...stack, nextCursor] }); }}
      />
    </Card>
  );
}

/** The left nav, per the memory screen scale fix: topics and their
 *  counts, nothing else — no inline note rows, so the column stays a
 *  handful of buttons whether the vault holds 20 notes or 20,000.
 *  "Recently confirmed" is a real first destination rather than an
 *  implicit empty selection, so the return path is always visible. */
function TopicNav({ counts, selected, onSelect }: {
  counts: Record<string, number>; selected: string; onSelect: (topic: string) => void;
}) {
  const isDesktop = useIsDesktop();
  return (
    <SideList aria-label="Topics" framed className="memory-scope-list" selected={selected} onSelect={onSelect}
              collapsible={!isDesktop}
              items={[
                { key: RECENT_TOPIC, label: 'Recently confirmed' },
                ...SCOPE_ORDER.map((topic) => ({ key: topic, label: SCOPE_LABELS[topic], count: counts[topic] ?? 0 })),
              ]} />
  );
}

/** The server-paged Notes tab (memory screen scale fix): the left column
 *  never holds more than the topic list, and the main pane fetches at
 *  most 20 notes at a time regardless of vault size. Gated in `NotesTab`
 *  on `memory.topics`/`memory.recent` being wired, so this only ever
 *  mounts against a backend that actually serves the paged shape. */
function PagedNotesTab({ onOpenDreamer }: { onOpenDreamer: () => void }) {
  const [selectedTopic, setSelectedTopic] = useState(RECENT_TOPIC);
  const [selected, setSelected] = useState('');
  const lastNote = useRef('');
  if (selected) lastNote.current = selected;
  const [selectedSection, setSelectedSection] = useState<'note' | 'history'>('note');
  const [query, setQuery] = useState('');
  const topics = useServerQuery<TopicsResponse>('memory.topics');
  const [recentPage, setRecentPage] = useState(1);
  const recent = useServerQuery<{ entries: TreeEntry[]; total?: number }>('memory.recent', { limit: RECENT_NOTES_PAGE, offset: (recentPage - 1) * RECENT_NOTES_PAGE });
  const search = useServerQuery<{ hits: TreeEntry[] }>(
    'memory.search', { text: query.trim() }, { enabled: query.trim().length > 1 });

  const counts = useMemo(() => {
    const out: Record<string, number> = {};
    for (const t of topics.data?.topics ?? []) out[t.topic] = t.count;
    return out;
  }, [topics.data]);

  const chooseTopic = (topic: string) => {
    setSelectedTopic(topic);
    setSelected('');
    setSelectedSection('note');
  };

  const openNote = (id: string, section: 'note' | 'history') => {
    setSelectedSection(section);
    setSelected(id);
  };

  return (
    <div className="flex h-full min-h-0 flex-col gap-md">
      <div className="flex flex-wrap items-center justify-between gap-x-md text-body text-fg-faint">
        <span>{topics.data ? livenessLineFromTopics(topics.data) : ''}</span>
        <TidiedLink onOpen={onOpenDreamer} />
      </div>
      <div className="memory-workspace">
        <div className={`memory-library ${selected ? 'memory-library-selected' : ''}`}>
          <SearchField
            leading={<Search size={ICON.inline} strokeWidth={1.5} />}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="search memory"
            aria-label="search memory"
          />
          {query.trim().length > 1 ? (
            <div className="memory-scope-list">
              {(search.data?.hits ?? []).map((hit) => (
                <NoteRow
                  key={hit.id}
                  entry={hit}
                  selected={selected === hit.id}
                  onSelect={() => { openNote(hit.id, 'note'); setQuery(''); }}
                />
              ))}
              {search.data && !search.data.hits.length && (
                <EmptyLine className="px-sm py-2xs">No matches</EmptyLine>
              )}
            </div>
          ) : (
            <>
              {topics.isLoading && <LoadingLine>Loading the list…</LoadingLine>}
              <TopicNav counts={counts} selected={selectedTopic} onSelect={chooseTopic} />
            </>
          )}
          <div className="flex items-start gap-sm text-body text-fg-faint">
            <Plus size={ICON.micro} className="mt-2xs shrink-0" />
            <span>Say “remember that…” or “that’s wrong…” — conversation writes; this page reads and prunes.</span>
          </div>
        </div>

        <SplitView
          className="min-w-0 md:h-full"
          open={Boolean(selected)}
          onClose={() => setSelected('')}
          label="note"
          title="Note"
          reader={lastNote.current ? (
            <NotePane
              id={lastNote.current}
              embedded
              onBack={() => setSelected('')}
              onSelect={(id) => openNote(id, 'note')}
              onForgot={() => setSelected('')}
              initialSection={selectedSection}
            />
          ) : null}
          list={selectedTopic !== RECENT_TOPIC ? (
          <TopicNotes
            topic={selectedTopic}
            total={counts[selectedTopic]}
            selectedId={selected}
            onRead={(id) => openNote(id, 'note')}
          />
        ) : (
          <RecentNotes
            selectedId={selected}
            pager={(() => { const total = recent.data?.total; return (
              <Pager
                page={recentPage}
                pageCount={total !== undefined ? Math.max(1, Math.ceil(total / RECENT_NOTES_PAGE)) : undefined}
                hasNext={total !== undefined && recentPage * RECENT_NOTES_PAGE < total}
                pending={recent.isFetching}
                onPrev={() => setRecentPage((p) => Math.max(1, p - 1))}
                onNext={() => setRecentPage((p) => p + 1)}
              />); })()}
            entries={recent.data?.entries ?? []}
            loading={recent.isLoading}
            error={Boolean(recent.error)}
            onRead={(id) => openNote(id, 'note')}
          />
        )}
        />
      </div>
    </div>
  );
}

/** Whether this backend serves the paged shape at all (`memory.topics`/
 *  `memory.recent` are both new query names, so their absence is the
 *  unambiguous signal — see `LegacyNotesTab`'s own docstring for why
 *  branching on capability beats trying to sniff an unpaged response). */
function NotesTab({ onOpenDreamer }: { onOpenDreamer: () => void }) {
  const paged = useWired({ queries: ['memory.topics', 'memory.recent'] });
  return paged.wired ? <PagedNotesTab onOpenDreamer={onOpenDreamer} /> : <LegacyNotesTab onOpenDreamer={onOpenDreamer} />;
}

/** A search jump to one note: `/memory?note=<id>`. The id is looked up and
 *  nothing else — an id the server doesn't know gets a "not found" pane, never
 *  the first note or the notes list standing in for it (entity identity,
 *  ADR 0035). Closing clears the param, as `?task=` does. */
function NoteDeepLink({ id, onClose, onSelect }: { id: string; onClose: () => void; onSelect: (id: string) => void }) {
  const note = useServerQuery<NoteDetail>('memory.note', { id });
  const missing = note.error != null && (note.error as { code?: string }).code === 'not_found';
  if (missing) {
    return (
      <div className="memory-reading memory-note-pane flex flex-col gap-md px-xl py-lg" style={PANEL_BG} role="alert">
        <div className="text-body text-fg">That note isn't here any more.</div>
        <div className="text-body text-fg-faint">It was forgotten, or the link is wrong. Nothing else has been opened in its place.</div>
        <div><Button variant="ghost" size="compact" onClick={onClose}>Back to notes</Button></div>
      </div>
    );
  }
  return <NotePane id={id} backLabel="back to notes" onBack={onClose} onSelect={onSelect} onForgot={onClose} />;
}

export function VaultMemory() {
  const [params, setParams] = useSearchParams();
  const tabParam = params.get('tab');
  const noteParam = params.get('note');
  const sessionParam = params.get('session');
  const [tab, setTab] = useState<MemoryTab>(() =>
    (MEMORY_TABS as readonly string[]).includes(tabParam ?? '') ? (tabParam as MemoryTab) : noteParam ? 'notes' : initialTab());

  // a jump from search while this page is already open
  useEffect(() => {
    if ((MEMORY_TABS as readonly string[]).includes(tabParam ?? '')) setTab(tabParam as MemoryTab);
    else if (noteParam) setTab('notes');
  }, [tabParam, noteParam]);

  // entering a tab remounts its list, so every tab opens on page 1
  const [epoch, setEpoch] = useState<Record<MemoryTab, number>>({ notes: 0, sessions: 0, dreamer: 0 });
  const chooseTab = (next: MemoryTab) => {
    if (next !== tab) setEpoch((e) => ({ ...e, [next]: e[next] + 1 }));
    setTab(next);
    try { sessionStorage.setItem(TAB_STORAGE_KEY, next); } catch { /* session storage unavailable */ }
  };
  const clearParams = (...keys: string[]) => {
    const next = new URLSearchParams(params);
    for (const k of keys) next.delete(k);
    setParams(next, { replace: true });
  };

  return (
    <Page className="memory-screen vori-bounce min-h-0 overflow-hidden"
          header={{
            info: <InfoIcon surface="memory" />,
            description: 'What Ginu has learned about you and your work, and the sessions that shaped it. Conversation writes; this page reads and prunes.',
          }}>
      <Segmented
        options={MEMORY_TABS}
        value={tab}
        onChange={chooseTab}
        variant="underline"
        tabs={{ id: 'memory', label: 'Memory view' }}
        format={(value) => TAB_LABELS[value]}
      />

      <section
        id="memory-panel-notes"
        role="tabpanel"
        aria-labelledby="memory-tab-notes"
        hidden={tab !== 'notes'}
        className="min-h-0 flex-1 overflow-hidden"
      >
        {noteParam
          ? <NoteDeepLink id={noteParam} onClose={() => clearParams('note')}
                          onSelect={(id) => { const next = new URLSearchParams(params); next.set('note', id); setParams(next, { replace: true }); }} />
          : <NotesTab key={epoch.notes} onOpenDreamer={() => chooseTab('dreamer')} />}
      </section>

      <section
        id="memory-panel-sessions"
        role="tabpanel"
        aria-labelledby="memory-tab-sessions"
        hidden={tab !== 'sessions'}
        className="min-h-0 flex-1 overflow-hidden max-md:overflow-y-auto"
      >
        <SessionsPanel key={epoch.sessions} focus={sessionParam} onFocusClose={() => clearParams('session', 'seq')} />
      </section>

      <section
        id="memory-panel-dreamer"
        role="tabpanel"
        aria-labelledby="memory-tab-dreamer"
        hidden={tab !== 'dreamer'}
        className="min-h-0 flex-1 overflow-hidden max-md:overflow-y-auto"
      >
        <div className="flex min-h-0 flex-col gap-md md:h-full">
          <DreamerControl />
          <DreamerPanel key={epoch.dreamer} />
        </div>
      </section>
    </Page>
  );
}
