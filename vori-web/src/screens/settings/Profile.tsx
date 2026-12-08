import { InlineAlert } from '../../components/InlineAlert';
import { Card } from '../../components/Card';
import { SectionHeader } from '../../components/Header';
import { Button } from '../../components/Button';
import { Segmented } from '../../components/Segmented';
import { TextField } from '../../components/Field';
import { IconButton } from '../../components/IconButton';
import { EmptyState } from '../../components/EmptyState';
import { Presence } from '../../components/Presence';
/** Profile values are keyed by the server field key. Drafts survive broadcasts.
 *  The key never reaches the screen as a heading (profile brief P2): each
 *  field renders under a human label, and unknown keys are humanised. */
import { Check, ChevronLeft, ChevronRight, Pencil, Trash2, X } from 'lucide-react';
import { useRef, useState } from 'react';
import type { ProfileField, UsageSession } from 'vori-types';
import { AccountRow } from '../../account/AccountRow';
import { AvatarPicker } from '../../account/AvatarPicker';
import { connection } from '../../connection/connection';
import { ConfirmDialog } from '../../components/ConfirmDialog';
import { NotWired } from '../../components/NotWired';
import { Tooltip } from '../../components/Tooltip';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { useProfile } from '../../store/slices';
import { useWired } from '../../store/wired';
import { GroupPage } from './shared';
import { ICON } from '../../components/icons'
import './profile.css';

type UsageDay = { start: number; label: string; minutes: number };

/** Ten rows a page (profile brief P1): the explicit requirement. */
const SESSIONS_PER_PAGE = 10;

const FIELD_LABELS: Record<string, string> = {
  name: 'Name',
  call_me: 'What to call you',
  role: 'Role',
  current_work: 'Current work',
  timezone: 'Timezone',
  location: 'Location',
};

export function fieldLabel(key: string): string {
  const known = FIELD_LABELS[key];
  if (known) return known;
  const words = key.replace(/[_-]+/g, ' ').trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : key;
}

function validUsage(rows: UsageSession[] | undefined): UsageSession[] {
  if (!Array.isArray(rows)) return [];
  return rows.filter((row) => row && typeof row.session === 'string'
    && Number.isFinite(row.started_ms) && Number.isFinite(row.ended_ms)
    && Number.isFinite(row.turns));
}

function usageDays(rows: UsageSession[], now = new Date()): UsageDay[] {
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  return Array.from({ length: 30 }, (_, index) => {
    const startDate = new Date(today);
    startDate.setDate(startDate.getDate() - (29 - index));
    const endDate = new Date(startDate);
    endDate.setDate(endDate.getDate() + 1);
    const start = startDate.getTime();
    const end = endDate.getTime();
    const duration = rows.reduce((total, row) => {
      const rowStart = Math.max(start, row.started_ms);
      const rowEnd = Math.min(end, Math.max(row.started_ms, row.ended_ms));
      return total + Math.max(0, rowEnd - rowStart);
    }, 0);
    return {
      start,
      label: startDate.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }),
      minutes: duration / 60_000,
    };
  });
}

function minutesLabel(minutes: number): string {
  const rounded = Math.round(minutes);
  return `${rounded} ${rounded === 1 ? 'minute' : 'minutes'}`;
}

function durationLabel(started: number, ended: number): string {
  const minutes = Math.max(0, ended - started) / 60_000;
  if (minutes < 1) return '<1 min';
  const rounded = Math.round(minutes);
  const hours = Math.floor(rounded / 60);
  const remainder = rounded % 60;
  if (!hours) return `${rounded} min`;
  return remainder ? `${hours} hr ${remainder} min` : `${hours} hr`;
}

/** The session table, ten rows a page, newest page first. Paging is a
 *  frontend concern: the rows are already here, this just stops rendering
 *  all of them at once. The heading states the true total so paging hides
 *  nothing about the scale. */
function SessionsTable({ rows }: { rows: UsageSession[] }) {
  const [page, setPage] = useState(0);
  const pages = Math.max(1, Math.ceil(rows.length / SESSIONS_PER_PAGE));
  const current = Math.min(page, pages - 1);
  const first = current * SESSIONS_PER_PAGE;
  const visible = rows.slice(first, first + SESSIONS_PER_PAGE);
  const total = rows.length;

  return <Card className="profile-sessions">
    <div className="profile-sessions-head">
      <h3 className="text-subhead text-fg">Sessions</h3>
      {total > 0 && <span className="text-body text-fg-muted">{total} {total === 1 ? 'session' : 'sessions'} in the last 30 days</span>}
    </div>
    {total ? <>
      <div className="profile-session-table" role="table" aria-label="Sessions from the last 30 days">
        <div className="vori-content-enter profile-session-row profile-session-header text-label text-fg-muted" role="row"><span role="columnheader">Started</span><span role="columnheader">Duration</span><span role="columnheader">Turns</span></div>
        {visible.map((row) => <div className="vori-content-enter profile-session-row text-body text-fg" role="row" key={`${row.session}-${row.started_ms}`}>
          <span role="cell">{new Date(row.started_ms).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })}</span>
          <span role="cell">{durationLabel(row.started_ms, row.ended_ms)}</span>
          <span role="cell">{Math.max(0, Math.floor(row.turns))}</span>
        </div>)}
      </div>
      {pages > 1 && <nav className="profile-paging" aria-label="Session pages">
        <Button type="button" size="touch" variant="ghost" className="inline-flex items-center justify-center gap-sm" disabled={current === 0} onClick={() => setPage(current - 1)}>
          <ChevronLeft size={ICON.control} aria-hidden="true" />Newer
        </Button>
        <Button type="button" size="touch" variant="ghost" className="inline-flex items-center justify-center gap-sm" disabled={current >= pages - 1} onClick={() => setPage(current + 1)}>
          Older<ChevronRight size={ICON.control} aria-hidden="true" />
        </Button>
        <span className="profile-paging-count text-body text-fg-muted" aria-live="polite">
          {first + 1}–{first + visible.length} of {total}
        </span>
      </nav>}
    </> : <EmptyState heading="No sessions in the last 30 days" description="Your next conversation on this machine will appear here." />}
  </Card>;
}

function Usage({ rows }: { rows: UsageSession[] | undefined }) {
  const sessions = validUsage(rows);
  if (!sessions.length) return <Card as="section" className="profile-usage profile-usage-summary" aria-labelledby="profile-usage-heading">
    <div className="space-y-2xs"><SectionHeader id="profile-usage-heading">Usage</SectionHeader><p className="text-body text-fg-muted">Your last 30 days on this machine.</p></div>
    <EmptyState heading="No usage recorded yet" description="Sessions will appear here after Ginu records local history." />
  </Card>;

  const days = usageDays(sessions);
  const maximum = Math.max(...days.map((day) => day.minutes), 1);
  const windowStart = days[0].start;
  const windowEnd = new Date(days[days.length - 1].start);
  windowEnd.setDate(windowEnd.getDate() + 1);
  const recent = sessions
    .filter((row) => Math.max(row.started_ms, row.ended_ms) >= windowStart && row.started_ms < windowEnd.getTime())
    .sort((a, b) => b.started_ms - a.started_ms);

  return <section className="profile-usage" aria-labelledby="profile-usage-heading">
    <Card className="profile-usage-summary">
    <div className="space-y-2xs"><SectionHeader id="profile-usage-heading">Usage</SectionHeader><p className="text-body text-fg-muted">Your last 30 days on this machine.</p></div>
    <div className="profile-chart" role="list" aria-label="Daily usage for the last 30 days">
      {days.map((day) => <div key={day.start} className="profile-chart-day" role="listitem" aria-label={`${new Date(day.start).toLocaleDateString(undefined, { dateStyle: 'long' })}, ${minutesLabel(day.minutes)}`}>
        <span className="profile-chart-bar" style={{ height: `${(day.minutes / maximum) * 100}%` }} aria-hidden="true" />
      </div>)}
    </div>
    <div className="profile-chart-axis text-label text-fg-muted" aria-hidden="true"><span>{days[0].label}</span><span>{days[days.length - 1].label}</span></div>
    </Card>
    <Card className="profile-usage-equivalent">
      <h3 className="text-subhead text-fg">Daily minutes</h3>
      <dl className="profile-usage-days text-body">
        {days.map((day) => <div key={day.start}><dt>{day.label}</dt><dd>{minutesLabel(day.minutes)}</dd></div>)}
      </dl>
    </Card>
    <SessionsTable rows={recent} />
  </section>;
}

function Field({ field, canEdit, canDelete }: { field: ProfileField; canEdit: boolean; canDelete: boolean }) {
  const label = fieldLabel(field.key);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState('');
  const [pending, setPending] = useState<'save' | 'delete' | null>(null);
  const [error, setError] = useState('');
  const editButton = useRef<HTMLButtonElement>(null);
  const finish = () => { setEditing(false); requestAnimationFrame(() => editButton.current?.focus()); };
  const save = () => {
    if (pending || !canEdit) return;
    setPending('save'); setError('');
    connection.act('profile_set', { key: field.key, value: draft }, (ok, why) => {
      setPending(null);
      if (ok) finish(); else setError(why || 'Could not save this detail. Your draft is still here.');
    });
  };
  return <section className="profile-field" aria-label={label} aria-busy={!!pending}>
    <h3 className="profile-field-label text-body text-fg-muted">{label}</h3>
    <div className="profile-value">
      {editing ? <form onSubmit={(event) => { event.preventDefault(); save(); }} className="space-y-md">
        <TextField autoFocus aria-label={`${label} value`} size="touch" value={draft} disabled={!!pending || !canEdit}
          onChange={(event) => setDraft(event.target.value)} onKeyDown={(event) => { if (event.key === 'Escape' && !pending) { event.preventDefault(); setError(''); finish(); } }} />
        <div className="profile-actions">
          <Button pending={pending === 'save'} size="touch" variant="secondary" className="inline-flex items-center justify-center gap-sm" type="submit" disabled={!!pending || !canEdit}><Check size={ICON.control} aria-hidden="true" />{pending === 'save' ? 'Saving…' : 'Save'}</Button>
          <Button size="touch" variant="ghost" className="inline-flex items-center justify-center gap-sm" type="button" disabled={!!pending} onClick={() => { setError(''); finish(); }}><X size={ICON.control} aria-hidden="true" />Cancel</Button>
        </div>
      </form> : <p className="profile-detail text-body text-fg">
        <span>{field.value || <span className="text-fg-muted">No value</span>}</span>
        <span className="profile-source font-mono text-label text-fg-muted">{pending === 'delete' ? 'deleting…' : field.learned || 'source not reported'}</span>
      </p>}
      <Presence>{error && <InlineAlert tone="error" bare className="profile-feedback">{error}</InlineAlert>}</Presence>
    </div>
    <Presence>{!editing && <div className="profile-actions profile-field-actions">
      <Tooltip content="Edit">
        <IconButton ref={editButton} size="compact" variant="ghost" tooltip={false} label={`Edit ${label}`} disabled={!canEdit || !!pending} onClick={() => { setDraft(field.value); setEditing(true); setError(''); }}><Pencil size={ICON.inline} aria-hidden="true" /></IconButton>
      </Tooltip>
      <Tooltip content="Delete">
        <IconButton pending={pending === 'delete'} size="compact" variant="ghost" tooltip={false} label={`Delete ${label}`} disabled={!canDelete || !!pending} onClick={() => {
          if (pending) return;
          setPending('delete'); setError('');
          connection.act('profile_delete', { key: field.key }, (ok, why) => { setPending(null); if (!ok) setError(why || 'Could not delete this detail. Try again.'); });
        }}><Trash2 size={ICON.inline} aria-hidden="true" /></IconButton>
      </Tooltip>
    </div>}</Presence>
  </section>;
}

const RESET_COPY = 'This computer will be counted as a new installation. Your own usage view is unaffected — it is read from this machine, not from us.';

function ResetInstallation() {
  const available = useWired({ acts: ['reset_installation'] }).wired;
  const [confirming, setConfirming] = useState(false);
  const [pending, setPending] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  return <Card as="section" className="profile-reset" aria-labelledby="profile-reset-heading">
    <div className="space-y-2xs">
      <SectionHeader id="profile-reset-heading">Installation identifier</SectionHeader>
      <p className="text-body text-fg-muted">Reset the random identifier used for usage statistics.</p>
    </div>
    <Button disabled={!available} onClick={() => { setNotice(''); setError(''); setConfirming(true); }}>Reset the installation identifier</Button>
    <Presence>{!available && <p className="text-body text-fg-muted">This server does not support identifier reset.</p>}</Presence>
    <Presence>{notice && <p role="status" className="text-body text-fg">{notice}</p>}</Presence>
    <ConfirmDialog open={confirming} onClose={() => setConfirming(false)} ariaLabel="Reset the installation identifier"
      title="Reset the installation identifier?" variant="danger" pending={pending} confirmDisabled={!available}
      confirmLabel={pending ? 'Resetting…' : 'Reset identifier'}
      onConfirm={() => {
        setPending(true);
        connection.act('reset_installation', {}, (ok, why) => {
          setPending(false);
          if (ok) { setConfirming(false); setNotice('Installation identifier reset.'); }
          else setError(why || 'Could not reset the installation identifier.');
        });
      }}>
      <p className="text-body text-fg-muted">{RESET_COPY}</p>
      <Presence>{error && <InlineAlert tone="error" bare>{error}</InlineAlert>}</Presence>
    </ConfirmDialog>
  </Card>;
}

const ASK_MODES = [
  { mode: 'on', label: 'On' },
  { mode: 'later', label: 'Not now' },
  { mode: 'never', label: 'Never' },
] as const;
const ASK_LABELS = ASK_MODES.map((m) => m.label);

/** Whether Ginu may ask for missing profile details when the room is quiet.
 *  The register's file is the truth; this reads its mirror in the slice. */
function AskRow() {
  const wired = useWired({ acts: ['profile_ask_set'] }).wired;
  const current = useProfile((s) => s.data.ask?.mode) ?? 'on';
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState('');
  // An older server has no setting to show: "On" would be a guess.
  if (!wired) return null;
  return <Card as="section" className="profile-fields" aria-labelledby="profile-ask-heading">
    <SectionHeader id="profile-ask-heading">Ask me by voice</SectionHeader>
    <p className="text-body text-fg-muted">When your profile is missing details, Ginu asks one question at a quiet moment. Not now asks again later; Never stops.</p>
    <div className="flex pt-sm" role="group" aria-label="Ask me by voice">
      <Segmented options={ASK_LABELS} value={ASK_MODES.find((m) => m.mode === (pending ?? current))?.label ?? ASK_MODES[0].label}
        onChange={(label) => {
          const mode = ASK_MODES.find((m) => m.label === label)?.mode;
          if (!mode || pending !== null || mode === current) return;
          setPending(mode); setError('');
          connection.act('profile_ask_set', { mode }, (ok, why) => { setPending(null); if (!ok) setError(why || 'Could not change this. Try again.'); });
        }} />
    </div>
    <Presence>{error && <InlineAlert tone="error" bare>{error}</InlineAlert>}</Presence>
  </Card>;
}

export function ProfileGroup() {
  const { wired } = useWired({ slices: ['profile'] });
  const canEdit = useWired({ acts: ['profile_set'] }).wired;
  const canDelete = useWired({ acts: ['profile_delete'] }).wired;
  const fields = useProfile((s) => s.data.fields) ?? [];
  const usage = useProfile((s) => s.data.usage);
  return <GroupPage icon={<InfoIcon surface="profile" />} description="What Ginu knows about you. Review your details, correct a value or remove something Ginu should forget.">
    <div className="profile-screen">
      {!wired ? <NotWired what="profile" /> : <>
        <AccountRow />
        <AvatarPicker />
        <AskRow />
        <Presence>{(!canEdit || !canDelete) && <InlineAlert tone="info">{!canEdit && !canDelete ? 'Editing and deleting are unavailable on this server.' : !canEdit ? 'Editing is unavailable on this server.' : 'Deleting is unavailable on this server.'}</InlineAlert>}</Presence>
        {fields.length ? <Card as="section" className="profile-fields" aria-labelledby="profile-fields-heading"><SectionHeader id="profile-fields-heading">Your details</SectionHeader>{fields.map((field) => <Field key={field.key} field={field} canEdit={canEdit} canDelete={canDelete} />)}</Card>
          : <EmptyState role="status" heading="Nothing learned yet" description="When the session reports profile details, you can review them here." />}
        <Usage rows={usage} />
      </>}
      <ResetInstallation />
    </div>
  </GroupPage>;
}
