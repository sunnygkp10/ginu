/**
 * Settings > Voice > Listening > Owner detection.
 *
 * Everything here is reported state: `settings.owner` is the session's own
 * `_owner_view()`, and every control is an act whose reply is shown, never
 * an optimistic flip. An older backend sends no `owner` field — the section
 * then says it is unavailable instead of drawing a switch with nothing
 * behind it.
 *
 * The notice banner is exported for Home too. It is on screen only: nothing
 * here, or in the session code behind it, speaks.
 * One voiceprint per microphone: a backend that sends `prints` gets a row per print and
 * records for the mic in use; an older one sends none and keeps the single
 * status line.
 */
import { InlineAlert } from '../../components/InlineAlert';
import { Card } from '../../components/Card';
import { SectionHeader } from '../../components/Header';
import { Button } from '../../components/Button';
import { CircleCheck, CircleDashed, CircleX, Fingerprint, TriangleAlert } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import type { ActParams, OwnerEnrolment, OwnerPrintRow, OwnerScore, OwnerState } from 'vori-types';
import { ConfirmDialog } from '../../components/ConfirmDialog';
import { Presence } from '../../components/Presence';
import { connection } from '../../connection/connection';
import { EnableToggle } from '../../extensions/shared/EnableToggle';
import { isRemoteClient } from '../../remote/connect';
import { useSettings } from '../../store/slices';
import { useWired } from '../../store/wired';
import { ICON } from '../../components/icons'

type OwnerAct = 'owner_set' | 'owner_enrol_start' | 'owner_enrol_cancel' | 'owner_enrol_close' | 'owner_delete_print' | 'owner_notice_dismiss' | 'owner_attribute_unknown' | 'owner_set_line';
const OWNER_ACTS: OwnerAct[] = ['owner_set', 'owner_enrol_start', 'owner_enrol_cancel', 'owner_enrol_close', 'owner_delete_print', 'owner_notice_dismiss'];

/** One act in flight at a time per caller; `pending` names it so only that
 *  button spins. The reply (ok, why) becomes the feedback line. */
export function useOwnerAct() {
  const lock = useRef(false);
  const [pending, setPending] = useState<OwnerAct | null>(null);
  const [notice, setNotice] = useState({ text: '', error: false });
  const run = <K extends OwnerAct,>(name: K, params: ActParams[K], done?: (ok: boolean) => void) => {
    if (lock.current) return;
    lock.current = true; setPending(name); setNotice({ text: '', error: false });
    connection.act(name, params, (ok, why) => {
      lock.current = false; setPending(null);
      setNotice({ text: why || (ok ? '' : 'That did not work. Try again.'), error: !ok });
      done?.(ok);
    });
  };
  return { pending, run, notice };
}

export function useOwnerState(): OwnerState | undefined {
  return useSettings((s) => s.data.owner);
}

const TERMINAL = new Set(['finished', 'cancelled', 'error']);
const recordedDate = (epoch: number | null) => epoch ? new Date(epoch * 1000).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' }) : '';

function Feedback({ notice }: { notice: { text: string; error: boolean } }) {
  if (notice.error) return <InlineAlert tone="error" bare className="voice-feedback">{notice.text}</InlineAlert>;
  return <div className="voice-feedback text-body text-fg-muted" role="status">{notice.text}</div>;
}

/** "No voiceprint for this mic yet" (per-mic plan §4.4): the mic in use has
 *  no voiceprint of its own while others exist. Record starts the guided
 *  recording for that mic in one tap and opens it; Not now silences this
 *  mic for the session. Never changes the switch, never spoken. */
function noPrintBanner(owner: OwnerState, action: ReturnType<typeof useOwnerAct>, navigate: (to: string) => void, phone = false) {
  // A phone client viewing a desk-mic session would record the desk mic, not itself.
  const blocker = isRemoteClient() && owner.mic ? 'Record at the computer’s microphone, not the phone.' : owner.can_record ? null : owner.record_blocker;
  return <InlineAlert tone="info" stacked icon={<Fingerprint size={ICON.control} strokeWidth={1.5} />} aria-live="polite" aria-label="Owner detection notice"
    action={<div className="flex flex-col gap-md">
    {blocker && <p className="text-label text-fg-muted">{blocker}</p>}
    <div className="flex flex-wrap gap-sm">
      <Button size="compact" variant="secondary" pending={action.pending === 'owner_enrol_start'} disabled={!!action.pending || !!blocker}
        onClick={() => action.run('owner_enrol_start', {}, (ok) => { if (ok) navigate('/settings/voice?tab=Listening'); })}>Record</Button>
      <Button size="compact" variant="ghost" pending={action.pending === 'owner_notice_dismiss'} disabled={!!action.pending} onClick={() => action.run('owner_notice_dismiss', {})}>Not now</Button>
    </div>
    {action.notice.error && <Feedback notice={action.notice} />}
    </div>}>
    {phone ? 'Voices on the phone aren’t being checked yet. Record a phone voiceprint?' : 'No voiceprint for this mic yet. Record one now?'}
  </InlineAlert>;
}

/** The on-screen-only notice. Home and the section both render it. */
export function OwnerNotice() {
  const owner = useOwnerState();
  const { wired } = useWired({ acts: ['owner_set', 'owner_notice_dismiss'] });
  const action = useOwnerAct();
  const navigate = useNavigate();
  const notice = owner?.notice;
  if (notice?.kind === 'no_print_for_mic' && owner) return <Presence>{wired && noPrintBanner(owner, action, navigate)}</Presence>;
  if (notice?.kind === 'no_phone_print' && owner) return <Presence>{wired && noPrintBanner(owner, action, navigate, true)}</Presence>;
  return <Presence>{notice && wired && <InlineAlert tone="warning" stacked aria-live="polite" aria-label="Owner detection notice"
    action={<div className="flex flex-col gap-md">
      <div className="flex flex-wrap gap-sm">
        <Button size="compact" variant="secondary" onClick={() => navigate('/settings/voice?tab=Listening&record=1')}>Re-record</Button>
        <Button size="compact" variant="secondary" pending={action.pending === 'owner_set'} disabled={!!action.pending} onClick={() => action.run('owner_set', { enabled: false })}>Turn off</Button>
        <Button size="compact" variant="ghost" pending={action.pending === 'owner_notice_dismiss'} disabled={!!action.pending} onClick={() => action.run('owner_notice_dismiss', {})}>Dismiss</Button>
      </div>
      {action.notice.error && <Feedback notice={action.notice} />}
    </div>}>
    Ginu is ignoring this voice because Owner detection is on. If that’s you, record your voiceprint again, or turn Owner detection off. Typing always works.
  </InlineAlert>}</Presence>;
}

function Slot({ item }: { item: OwnerEnrolment['items'][number] }) {
  if (item.ok === true) return <li className="owner-slot owner-slot-ok"><CircleCheck size={ICON.control} className="shrink-0 text-ok" aria-hidden="true" /><span className="text-body text-fg">Sample {item.n}: good</span></li>;
  if (item.ok === false) return <li className="owner-slot"><CircleX size={ICON.control} className="shrink-0 text-error" aria-hidden="true" /><span className="text-body text-fg">Sample {item.n}: {item.reason || 'not usable'} <span className="text-fg-muted">Try again.</span></span></li>;
  return <li className="owner-slot"><CircleDashed size={ICON.control} className="shrink-0 text-fg-faint" aria-hidden="true" /><span className="text-body text-fg-muted">Sample {item.n}: waiting</span></li>;
}

const STATE_LINE: Record<string, string> = {
  prompting: 'Ginu is speaking…',
  listening: 'Read the phrase now.',
  checking: 'Checking…',
};

function Recording({ enrolment, active, action }: { enrolment: OwnerEnrolment; active: boolean; action: ReturnType<typeof useOwnerAct> }) {
  const terminal = TERMINAL.has(enrolment.state);
  if (terminal) {
    const saved = enrolment.state === 'finished';
    return <Card className="flex flex-col gap-md" aria-live="polite">
      {saved ? <p className="flex items-center gap-sm text-subhead text-fg"><CircleCheck size={ICON.nav} className="shrink-0 text-ok" aria-hidden="true" />Voiceprint saved</p>
        : <p className="flex items-center gap-sm text-subhead text-fg"><CircleX size={ICON.nav} className="shrink-0 text-error" aria-hidden="true" />Nothing was saved</p>}
      <p className="text-body text-fg-muted">{saved ? (active ? 'Owner detection is on.' : 'Owner detection is off. Turn it on above to use your voiceprint.') : enrolment.message}</p>
      <div><Button size="touch" variant="secondary" className="inline-flex items-center justify-center gap-sm" pending={action.pending === 'owner_enrol_close'} disabled={!!action.pending} onClick={() => action.run('owner_enrol_close', {})}>{saved ? 'Done' : 'Close'}</Button></div>
    </Card>;
  }
  return <Card className="flex flex-col gap-md" aria-live="polite">
    {enrolment.mic_label && <p className="text-body text-fg-muted">Recording a voiceprint for <strong className="text-fg">{enrolment.mic_label}</strong>.</p>}
    <div className="flex flex-wrap items-baseline justify-between gap-sm">
      <p className="text-subhead text-fg">Phrase {enrolment.step} of {enrolment.total}</p>
      <p className="text-body text-fg-muted">{STATE_LINE[enrolment.state] ?? ''}</p>
    </div>
    <blockquote className="owner-phrase text-heading text-fg">{enrolment.prompt}</blockquote>
    <div className="space-y-sm">
      <div role="progressbar" aria-label="Voiceprint samples recorded" aria-valuemin={0} aria-valuemax={enrolment.total} aria-valuenow={enrolment.done} className="owner-progress"><span style={{ width: `${(enrolment.done / Math.max(1, enrolment.total)) * 100}%` }} /></div>
      <p className="text-body text-fg-muted">{enrolment.done} of {enrolment.total} done</p>
    </div>
    <ul className="owner-slots">{enrolment.items.map((item) => <Slot key={item.n} item={item} />)}</ul>
    {enrolment.tip && <p className="text-body text-fg"><span className="text-fg-muted">Tip: </span>{enrolment.tip}</p>}
    <div><Button size="touch" variant="secondary" className="inline-flex items-center justify-center gap-sm" pending={action.pending === 'owner_enrol_cancel'} disabled={!!action.pending} onClick={() => action.run('owner_enrol_cancel', {})}>Cancel recording</Button></div>
  </Card>;
}

function Intro({ onStart, onCancel, pending, blocker }: { onStart: () => void; onCancel: () => void; pending: boolean; blocker: string | null }) {
  return <Card className="flex flex-col gap-md" role="group" aria-label="Before you record">
    <p className="text-subhead text-fg">Before you record</p>
    <ul className="owner-advice text-body text-fg">
      <li>Find a quiet room.</li>
      <li>Only you should be speaking.</li>
      <li>Record on the microphone you use, sitting where you normally sit. Ginu keeps a voiceprint for each microphone; to add one, choose that microphone in Devices, then record. While the phone is the input, you record a voiceprint for the phone, which judges phone audio only.</li>
    </ul>
    <p className="text-body text-fg-muted">This is advice; Ginu doesn’t check it. It checks each recording instead. You’ll read five short phrases; nothing is saved unless all five are good.</p>
    {blocker && <InlineAlert tone="error" bare>{blocker}</InlineAlert>}
    <div className="flex flex-wrap gap-sm">
      <Button size="touch" variant="secondary" className="inline-flex items-center justify-center gap-sm" pending={pending} disabled={pending || !!blocker} onClick={onStart}>Start</Button>
      <Button size="touch" variant="ghost" className="inline-flex items-center justify-center gap-sm" disabled={pending} onClick={onCancel}>Cancel</Button>
    </div>
  </Card>;
}

function Status({ owner }: { owner: OwnerState }) {
  const enrolment = owner.enrolment;
  if (enrolment && !TERMINAL.has(enrolment.state)) return <p className="flex items-center gap-sm text-body text-fg"><Fingerprint size={ICON.control} className="shrink-0 text-fg-muted" aria-hidden="true" />Recording… {enrolment.done} of {enrolment.total}</p>;
  switch (owner.print.status) {
    case 'recorded':
      return <p className="flex flex-wrap items-center gap-x-sm text-body text-fg"><CircleCheck size={ICON.control} className="shrink-0 text-ok" aria-hidden="true" /><span className="text-ok">Voiceprint recorded</span><span className="text-fg-muted">{recordedDate(owner.print.recorded_at)} · {owner.print.samples} samples</span></p>;
    case 'legacy':
      return <p className="flex items-center gap-sm text-body text-fg"><CircleDashed size={ICON.control} className="shrink-0 text-fg-muted" aria-hidden="true" />An older voiceprint is on file and is not used. Record a new one.</p>;
    case 'unreadable':
      return <p className="flex items-center gap-sm text-body text-fg"><TriangleAlert size={ICON.control} className="shrink-0 text-error" aria-hidden="true" />The voiceprint file could not be read. It was set aside.</p>;
    default:
      return <p className="flex items-center gap-sm text-body text-fg"><CircleDashed size={ICON.control} className="shrink-0 text-fg-muted" aria-hidden="true" />No voiceprint recorded</p>;
  }
}

const UNKNOWN = 'unknown';

function PrintRow({ row, owner, busy, onDelete, onAttribute, attributing }: {
  row: OwnerPrintRow; owner: OwnerState; busy: boolean; onDelete: () => void; onAttribute: () => void; attributing: boolean;
}) {
  const unknown = row.key_id === UNKNOWN;
  const phone = !!row.phone;
  const mic = owner.mic;
  const name = unknown ? 'Your first voiceprint (unknown mic)' : phone ? 'Phone' : row.label;
  const where = unknown ? 'used on mics without their own' : phone ? (row.in_use ? 'in use · judges only phone audio' : 'judges only phone audio') : row.in_use ? 'in use' : row.connected ? 'connected' : 'not connected';
  const recorded = row.status === 'recorded';
  const facts = recorded ? `${row.samples} samples · recorded ${recordedDate(row.recorded_at)}` : 'An older voiceprint, not used';
  const askAttribute = unknown && !!mic?.key_id && !mic.has_print;
  return <li className="owner-print-row" aria-label={name}>
    <p className="flex flex-wrap items-center gap-x-sm text-body text-fg">
      {recorded ? <CircleCheck size={ICON.control} className="shrink-0 text-ok" aria-hidden="true" /> : <CircleDashed size={ICON.control} className="shrink-0 text-fg-muted" aria-hidden="true" />}
      <span>{name}</span><span className="text-fg-muted">· {where} · {facts}</span>
    </p>
    {unknown && <p className="text-label text-fg-muted">Your first voiceprint doesn’t know which microphone it was recorded on. Ginu uses it on any microphone that has none of its own.</p>}
    <div className="flex flex-wrap items-center gap-sm">
      {askAttribute && <Button size="touch" variant="secondary" className="inline-flex items-center justify-center gap-sm" pending={attributing} disabled={busy} onClick={onAttribute}>Was this recorded on {mic!.label}?</Button>}
      {phone && !row.in_use && <span className="text-label text-fg-muted">Re-record while the phone is the input.</span>}
      {!unknown && !phone && !row.in_use && <Link to="/settings/voice?tab=Devices" className="text-label text-fg-muted underline transition hover:text-fg">Switch to this mic to re-record</Link>}
      <Button size="touch" variant="danger" className="inline-flex items-center justify-center gap-sm" disabled={busy} onClick={onDelete}>Delete</Button>
    </div>
  </li>;
}

function reasonOff(owner: OwnerState): string | null {
  if (owner.env_override) return `Set by an environment variable on this computer (VORI_OWNER_VERIFY), so it can’t be changed here.`;
  if (!owner.available) return 'The voiceprint model isn’t available on this computer, so every voice is accepted.';
  if (owner.guest_open) return 'Guest mode is on for this session: anyone may talk.';
  if (owner.active && owner.print.status !== 'recorded') return 'On, but no voiceprint is recorded, so it isn’t protecting yet.';
  return null;
}

const scoreTime = (ts: number | null) => ts ? new Date(ts * 1000).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' }) : '';

/** Recent match scores drawn on the slider's own scale, so you can see where
 *  your voice lands against the line. Green was answered, red was refused. */
function ScoreMarks({ scores, min, max }: { scores: OwnerScore[]; min: number; max: number }) {
  if (!scores.length || !(max > min)) return null;
  const at = (v: number) => `${Math.round(Math.min(100, Math.max(0, ((v - min) / (max - min)) * 100)) * 10) / 10}%`;
  return <div className="owner-marks" role="img" aria-label={`Recent match scores: ${scores.map((r) => `${r.score.toFixed(2)} ${r.accepted ? 'answered' : 'refused'}`).join(', ')}`}>
    {scores.map((r, i) => <span key={`${r.ts}-${i}`} className={`owner-mark ${r.accepted ? 'owner-mark-ok' : 'owner-mark-refused'}`} style={{ left: at(r.score) }} title={`${r.score.toFixed(2)} · ${r.accepted ? 'answered' : 'refused'}`} />)}
  </div>;
}

function RecentScores({ scores }: { scores: OwnerScore[] }) {
  if (!scores.length) return <p className="text-body text-fg-muted">No matches scored yet. Speak, and the last few scores show here.</p>;
  return <ul className="space-y-2xs" aria-label="Recent match scores">{[...scores].reverse().map((row, i) =>
    <li key={`${row.ts}-${i}`} className="flex flex-wrap items-baseline gap-x-sm text-body">
      <span className="font-mono text-fg">{row.score.toFixed(2)}</span>
      <span className={row.accepted ? 'text-ok' : 'text-error'}>{row.accepted ? 'accepted' : 'refused'}</span>
      <span className="text-fg-muted">{row.line !== null ? `line ${row.line.toFixed(2)} · ` : ''}{row.audio === 'remote' ? 'phone' : 'this computer'}{row.ts ? ` · ${scoreTime(row.ts)}` : ''}</span>
    </li>)}</ul>;
}

/** Strictness: the acceptance line, set by hand. Same shape as the
 *  turn-taking patience slider (draft, Apply, a second button), plus a reset
 *  to the automatic value and the recent scores to set it from. */
function Strictness({ owner, busy }: { owner: OwnerState; busy: boolean }) {
  const wired = useWired({ acts: ['owner_set_line'] }).wired;
  const action = useOwnerAct();
  const [draft, setDraft] = useState<number | null>(null);
  const line = owner.line;
  if (!line) return null;
  const dirty = draft !== null && draft !== line.value;
  const shown = draft ?? line.value;
  return <div className="space-y-md" role="group" aria-label="How sure before answering">
    <div className="space-y-2xs"><div className="flex flex-wrap items-center justify-between gap-md"><label htmlFor="owner-line" className="text-subhead text-fg">How sure before answering</label><output htmlFor="owner-line" className="font-mono text-body text-fg">{shown.toFixed(2)}</output></div>
    <p className="text-body text-fg-muted">How closely a voice must match your voiceprint before Ginu answers it.</p></div>
    <div className="owner-line-track">
      <input id="owner-line" type="range" min={line.min} max={line.max} step={0.01} value={shown} disabled={!wired || busy || !!action.pending} onChange={(event) => setDraft(Number(event.target.value))} />
      <ScoreMarks scores={owner.scores ?? []} min={line.min} max={line.max} />
    </div>
    <div className="flex justify-between gap-lg text-body text-fg-muted"><span>Answers more voices</span><span className="text-right">Answers only a close match</span></div>
    <p className="text-body text-fg-muted">A voice must score at least this to be answered. {line.custom ? `Set by you; the automatic line is ${line.default.toFixed(2)}.` : `Automatic: ${line.default.toFixed(2)}.`} The automatic line is worked out once, when you record a voiceprint, from how alike your recordings were (never above 0.70). It does not change as you talk; re-recording recalculates it. A change applies from the next thing you say.</p>
    <div className="flex flex-wrap gap-sm">
      <Button pending={action.pending === 'owner_set_line' && draft !== null} size="touch" variant="secondary" className="inline-flex items-center justify-center gap-sm" disabled={!wired || !dirty || !!action.pending || busy}
        onClick={() => draft !== null && action.run('owner_set_line', { value: draft }, (ok) => { if (ok) setDraft(null); })}>Apply line</Button>
      <Button size="touch" variant="ghost" className="inline-flex items-center justify-center gap-sm" disabled={!dirty || !!action.pending} onClick={() => setDraft(null)}>Cancel</Button>
      <Button pending={action.pending === 'owner_set_line' && draft === null} size="touch" variant="secondary" className="inline-flex items-center justify-center gap-sm" disabled={!wired || !line.custom || !!action.pending || busy}
        onClick={() => action.run('owner_set_line', { value: null }, (ok) => { if (ok) setDraft(null); })}>Reset to default</Button>
    </div>
    <p className="text-subhead text-fg">Recent matches, newest first</p>
    <RecentScores scores={owner.scores ?? []} />
    <Feedback notice={action.notice} />
  </div>;
}

export function OwnerDetection() {
  const owner = useOwnerState();
  const { wired } = useWired({ acts: OWNER_ACTS });
  const action = useOwnerAct();
  const [params, setParams] = useSearchParams();
  const [intro, setIntro] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState<OwnerPrintRow | 'all' | null>(null);
  const [deleteError, setDeleteError] = useState('');
  const [deleting, setDeleting] = useState(false);
  useEffect(() => {
    if (params.get('record') === '1') {
      setIntro(true);
      const next = new URLSearchParams(params); next.delete('record'); setParams(next, { replace: true });
    }
  }, [params, setParams]);
  const header = <header className="voice-heading"><Fingerprint size={ICON.nav} className="shrink-0 text-fg-muted" aria-hidden="true" /><div className="space-y-2xs"><SectionHeader>Owner detection</SectionHeader><p className="text-body text-fg-muted">Ginu only answers the voice you recorded. Typing always works.</p></div></header>;
  if (!owner || !wired) return <section className="voice-section" aria-label="Owner detection">{header}<p className="text-body text-fg-muted">Owner detection is unavailable on this server.</p></section>;
  const enrolment = owner.enrolment;
  const running = !!enrolment && !TERMINAL.has(enrolment.state);
  const recorded = owner.print.status === 'recorded';
  const why = reasonOff(owner);
  const start = () => action.run('owner_enrol_start', {}, (ok) => { if (ok) setIntro(false); });
  const prints = owner.prints;
  const mic = owner.mic;
  const perMic = !!prints;
  const micHasPrint = perMic ? !!mic?.has_print : recorded;
  const phoneHeld = !!owner.phone?.in_use;
  const recordLabel = phoneHeld
    ? (owner.phone?.has_print ? 'Re-record the phone voiceprint' : 'Record a phone voiceprint')
    : perMic && mic?.key_id
      ? (micHasPrint ? 'Re-record the voiceprint for this mic' : 'Record a voiceprint for this mic')
      : (recorded ? 'Re-record my voiceprint' : 'Record my voiceprint');
  const target = confirmDelete && confirmDelete !== 'all' ? confirmDelete : null;
  const last = !prints || prints.length <= 1;
  const targetName = target ? (target.key_id === UNKNOWN ? 'your first voiceprint' : target.label) : '';
  return <section className="voice-section" aria-label="Owner detection">
    {header}
    <OwnerNotice />
    <Card className="voice-patience">
      <div className="flex items-center justify-between gap-lg">
        <span id="owner-toggle-label" className="text-subhead text-fg">Owner detection</span>
        <EnableToggle label="Owner detection" enabled={owner.active} pending={action.pending === 'owner_set'} disabled={!!owner.env_override || !!action.pending}
          onToggle={(next) => action.run('owner_set', { enabled: next }, (ok) => { if (ok && next && !recorded) setIntro(true); })} />
      </div>
      {why && <p className="text-body text-fg-muted">{why}</p>}
      {perMic && prints.length > 0 && !running
        ? <ul className="owner-print-list" aria-label="Voiceprints">{prints.map((row) => <PrintRow key={row.key_id} row={row} owner={owner} busy={!!action.pending || running}
            attributing={action.pending === 'owner_attribute_unknown'}
            onAttribute={() => action.run('owner_attribute_unknown', {})}
            onDelete={() => { setDeleteError(''); setConfirmDelete(row); }} />)}</ul>
        : <div aria-live="polite"><Status owner={owner} /></div>}
      {perMic && mic && !mic.key_id && <p className="text-body text-fg-muted">This computer can’t tell microphones apart yet, so Ginu keeps one voiceprint.</p>}
      {enrolment ? <Recording enrolment={enrolment} active={owner.active} action={action} />
        : intro ? <Intro pending={action.pending === 'owner_enrol_start'} blocker={owner.can_record ? null : owner.record_blocker} onStart={start} onCancel={() => setIntro(false)} />
        : <>
          {(phoneHeld ? owner.phone?.has_print : micHasPrint) && <p className="text-body text-fg-muted">Re-recording keeps your current voiceprint in use until the new one is saved.</p>}
          {!owner.can_record && owner.record_blocker && <p className="text-body text-fg-muted">{owner.record_blocker}</p>}
          <div className="flex flex-wrap gap-sm">
            <Button size="touch" variant="secondary" className="inline-flex items-center justify-center gap-sm" disabled={!owner.can_record || !!action.pending} onClick={() => setIntro(true)}>{recordLabel}</Button>
            {!perMic && <Button size="touch" variant="danger" className="inline-flex items-center justify-center gap-sm" disabled={owner.print.status === 'none' || running || !!action.pending} onClick={() => { setDeleteError(''); setConfirmDelete('all'); }}>Delete my voiceprint</Button>}
          </div>
        </>}
      <Feedback notice={action.notice} />
    </Card>
    <Card className="voice-patience"><Strictness owner={owner} busy={running} /></Card>
    <ConfirmDialog open={!!confirmDelete} onClose={() => setConfirmDelete(null)}
      ariaLabel={target ? `Delete the voiceprint for ${targetName}?` : 'Delete your voiceprint?'}
      title={target ? `Delete the voiceprint for ${targetName}?` : 'Delete your voiceprint?'}
      variant="danger" pending={deleting} confirmLabel="Delete"
      onConfirm={() => {
        setDeleting(true); setDeleteError('');
        connection.act('owner_delete_print', target ? { key_id: target.key_id } : {}, (ok, why) => {
          setDeleting(false);
          if (ok) setConfirmDelete(null); else setDeleteError(why || 'Could not delete the voiceprint.');
        });
      }}>
      <p className="text-body text-fg-muted">{target && !last
        ? 'This can’t be undone. Ginu will use your other voiceprints on this microphone until you record a new one.'
        : 'The voiceprint is removed from this computer and can’t be recovered. The on/off setting is kept; until you record a new one, every voice is accepted.'}</p>
      {deleteError && <InlineAlert tone="error" bare>{deleteError}</InlineAlert>}
    </ConfirmDialog>
  </section>;
}
