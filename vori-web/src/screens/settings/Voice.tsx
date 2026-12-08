import { InlineAlert } from '../../components/InlineAlert';
import { Card } from '../../components/Card';
import { SectionHeader } from '../../components/Header';
import { EmptyLine } from '../../components/EmptyState';
import { Button } from '../../components/Button';
import { IconButton } from '../../components/IconButton';
import { PendingButton } from '../../components/PendingButton';
import { Presence } from '../../components/Presence';
/** Voice controls use the existing settings acts; reported state remains authoritative. */
import { Check, CircleCheck, Mic, Minus, Pause, Play, Plus, RefreshCw, Trash2, Volume2 } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import type { ActParams, MachineAudioDeviceRow } from 'vori-types';
import { connection } from '../../connection/connection';
import { NotWired } from '../../components/NotWired';
import { Segmented } from '../../components/Segmented';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { useLive } from '../../store/live';
import { useMachine, useSettings } from '../../store/slices';
import { useWired } from '../../store/wired';
import { useSearchParams } from 'react-router-dom';
import { Table, TableCell, TableRow, type TableColumn } from '../../components/Table';
import { DeviceList } from '../../audio/DeviceList';
import { MicMeter } from '../../audio/MicMeter';
import { TestSpeakerButton } from '../../audio/TestSpeakerButton';
import { useAudioChoice } from '../../audio/useAudioChoice';
import { isRemoteClient } from '../../remote/connect';
import { GroupPage, KNOWN_VOICES } from './shared';
import { OwnerQuickControls } from './OwnerQuickControls';
import { OwnerDetection } from './OwnerDetection';
import { useVoiceSample } from './voiceSample';
import { ICON } from '../../components/icons'
import './voice.css';

type VoiceAct = 'set_voice' | 'play_sample' | 'set_speed' | 'set_tone' | 'set_eagerness';
function useVoiceAction() {
  const lock = useRef(false);
  const [busy, setBusy] = useState(false);
  const [operation, setOperation] = useState('');
  const [notice, setNotice] = useState({ text: '', error: false });
  const run = <K extends VoiceAct,>(name: K, params: ActParams[K], success: string, done?: () => void) => {
    if (lock.current) return;
    setOperation(JSON.stringify(params));
    lock.current = true; setBusy(true); setNotice({ text: 'Applying…', error: false });
    connection.act(name, params, (ok, why) => {
      lock.current = false; setBusy(false);
      setNotice({ text: ok ? success : why || 'Could not apply this change. Try again.', error: !ok });
      if (ok) done?.();
    });
  };
  return { busy, run, notice, operation };
}
function Feedback({ notice }: { notice: { text: string; error: boolean } }) {
  if (notice.error) return <InlineAlert tone="error" bare className="voice-feedback">{notice.text}</InlineAlert>;
  return <div className="voice-feedback text-body text-fg-muted" role="status">{notice.text}</div>;
}
const voiceName = (id: string) => { const name = id.slice(3); return name.charAt(0).toUpperCase() + name.slice(1); };
function VoicePicker() {
  const current = useSettings((s) => s.data.voice);
  const choose = useWired({ acts: ['set_voice'] }).wired;
  const sample = useWired({ acts: ['play_sample'] }).wired;
  const action = useVoiceAction();
  const preview = useVoiceSample();
  return <section className="voice-section" aria-label="Voice selection">
    <header className="voice-heading"><Volume2 size={ICON.nav} className="shrink-0 text-fg-muted" aria-hidden="true" /><div className="space-y-2xs"><SectionHeader>Choose a voice</SectionHeader><p className="text-body text-fg-muted">Selecting a voice also plays a sample. Sample any voice without changing your selection.</p></div></header>
    <Presence>{!choose && <p className="text-body text-fg-muted">Voice selection is unavailable on this server.</p>}</Presence>
    <Presence>{!sample && <p className="text-body text-fg-muted">Samples are unavailable on this server.</p>}</Presence>
    <Presence>{(!current || !KNOWN_VOICES.includes(current)) && <p className="text-body text-fg-muted">{current ? `Current voice: ${current}. It is not in this build’s voice list.` : 'The session has not reported its current voice.'}</p>}</Presence>
    <fieldset><legend className="sr-only">Voice</legend><div className="voice-options">
      {KNOWN_VOICES.map((voice) => <div className={`voice-option ${voice === current ? 'voice-option-selected' : ''}`} key={voice}>
        <label className="voice-choice">
          <input type="radio" name="voice" value={voice} checked={current === voice} disabled={!choose || action.busy} aria-label={voiceName(voice)} onChange={() => action.run('set_voice', { voice }, `${voiceName(voice)} selected.`)} />
          <span className="min-w-0"><span className="block text-subhead text-fg">{voiceName(voice)}</span><span className="block font-mono text-body text-fg-muted">{voice}</span></span>
          {voice === current && <Check size={ICON.control} className="shrink-0 text-fg" aria-hidden="true" />}
        </label>
        {(() => { const mine = preview.state?.voice === voice ? preview.state : null; const playing = mine?.phase === 'playing';
          return <>
            <PendingButton pending={mine?.phase === 'loading'} className="voice-sample text-body" aria-label={`${playing ? 'Pause' : 'Play'} sample of ${voiceName(voice)}`} disabled={!sample || action.busy} onClick={() => preview.toggle(voice)}>{playing ? <Pause size={ICON.inline} aria-hidden="true" /> : <Play size={ICON.inline} aria-hidden="true" />}{playing ? 'Pause' : mine?.phase === 'paused' ? 'Resume' : 'Sample'}{voice === 'af_heart' && <span className="ml-auto font-mono text-label text-fg-faint">Default</span>}</PendingButton>
            {mine && mine.phase !== 'loading' && mine.duration > 0 && <div className="voice-progress" role="progressbar" aria-label={`${voiceName(voice)} sample progress`} aria-valuemin={0} aria-valuemax={Math.round(mine.duration * 10) / 10} aria-valuenow={Math.round(mine.elapsed * 10) / 10}><div style={{ width: `${Math.min(100, (mine.elapsed / mine.duration) * 100)}%` }} /></div>}
            {preview.error?.voice === voice && <InlineAlert tone="error" bare className="voice-sample-error">{preview.error.text}</InlineAlert>}
          </>; })()}
      </div>)}
    </div></fieldset>
    <Feedback notice={action.notice} />
  </section>;
}
const TONES = [
  { id: 'warm', title: 'Warm', note: 'Notices you as well as the task — how you seem, how late it is.' },
  { id: 'professional', title: 'Professional', note: 'The work and the facts, with the feeling taken out.' },
  { id: 'eager', title: 'Eager', note: 'Acknowledges and gets on with it. Still says once if something will not work.' },
] as const;
function Speech() {
  const settings = useSettings((s) => s.data);
  const speedWired = useWired({ acts: ['set_speed'] }).wired;
  const toneWired = useWired({ acts: ['set_tone'] }).wired;
  const speed = useVoiceAction(), tone = useVoiceAction();
  const value = settings.speed?.current;
  const reported = Number.isFinite(value) && value > 0;
  return <>
    <section className="voice-section" aria-label="Speech speed">
      <Card className="voice-speed"><div className="space-y-2xs"><SectionHeader>Speaking speed</SectionHeader><p className="text-body text-fg-muted">Change the pace of spoken replies.</p></div>
        <div className="voice-speed-control">
          <IconButton pending={speed.busy && speed.operation === JSON.stringify({ delta: -1 })} size="touch" className="voice-step" label="Decrease speaking speed" disabled={!speedWired || !reported || speed.busy || !!settings.speed?.min && value <= settings.speed.min} onClick={() => speed.run('set_speed', { delta: -1 }, 'Speaking speed updated.')}><Minus size={ICON.control} aria-hidden="true" /></IconButton>
          <output className="font-mono text-heading text-fg" aria-label="Speaking speed">{reported ? `${value.toFixed(1)}×` : 'Not reported'}</output>
          <IconButton pending={speed.busy && speed.operation === JSON.stringify({ delta: 1 })} size="touch" className="voice-step" label="Increase speaking speed" disabled={!speedWired || !reported || speed.busy || !!settings.speed?.max && value >= settings.speed.max} onClick={() => speed.run('set_speed', { delta: 1 }, 'Speaking speed updated.')}><Plus size={ICON.control} aria-hidden="true" /></IconButton>
        </div>
      </Card>
      <Presence>{!speedWired && <p className="text-body text-fg-muted">Speed changes are unavailable on this server.</p>}</Presence>
      <Feedback notice={speed.notice} />
    </section>
    <section className="voice-section" aria-label="Reply tone">
      <header className="space-y-2xs"><SectionHeader>Tone of replies</SectionHeader><p className="text-body text-fg-muted">Choose how Ginu approaches the conversation.</p></header>
      <fieldset><legend className="sr-only">Tone</legend><div className="voice-tones">{TONES.map((option) => <label className={`voice-tone ${settings.tone === option.id ? 'voice-option-selected' : ''}`} key={option.id}>
        <span className="flex items-center gap-md"><input type="radio" name="tone" value={option.id} aria-label={option.title} checked={settings.tone === option.id} disabled={!toneWired || tone.busy} onChange={() => tone.run('set_tone', { tone: option.id }, `${option.title} tone selected.`)} /><span className="text-subhead text-fg">{option.title}</span></span>
        <span className="text-body text-fg-muted">{option.note}</span>
      </label>)}</div></fieldset>
      <Presence>{!toneWired && <p className="text-body text-fg-muted">Tone changes are unavailable on this server.</p>}</Presence>
      <Presence>{!TONES.some((option) => option.id === settings.tone) && <p className="text-body text-fg-muted">Reported tone: {settings.tone || 'Not reported'}</p>}</Presence>
      <Feedback notice={tone.notice} />
    </section>
  </>;
}
// Mirrors vori/eagerness.py `describe()` / `describe_offset()` — same
// thresholds and step, kept in sync by hand because the words themselves
// are never sent over the wire, only the two raw numbers.
const EAGERNESS_STEP = 0.05;
function describeCentre(value: number): string {
  if (value >= 0.9) return 'very patient';
  if (value >= 0.82) return 'patient';
  if (value <= 0.55) return 'very eager';
  if (value <= 0.68) return 'eager';
  return 'balanced';
}
function describeOffset(offset: number): string {
  if (Math.abs(offset) < EAGERNESS_STEP / 2) return 'not adapting';
  return `adapting ${offset > 0 ? '+' : ''}${offset.toFixed(2)}`;
}
function Listening() {
  const settings = useSettings((s) => s.data);
  const wired = useWired({ acts: ['set_eagerness'] }).wired;
  const action = useVoiceAction();
  const [draft, setDraft] = useState<number | null>(null);
  const current = settings.adaptive?.eagerness;
  const offset = settings.adaptive?.eagerness_offset;
  const reported = Number.isFinite(current) && current >= 0.5 && current <= 0.95;
  const dirty = draft !== null && draft !== current;
  return <>
    <section className="voice-section" aria-label="Turn-taking">
      <header className="voice-heading"><Mic size={ICON.nav} className="shrink-0 text-fg-muted" aria-hidden="true" /><div className="space-y-2xs"><SectionHeader>Turn-taking patience</SectionHeader><p className="text-body text-fg-muted">Give yourself more time to finish a thought, or have Ginu respond sooner.</p></div></header>
      <Card className="voice-patience">
        <div className="flex flex-wrap items-center justify-between gap-md"><label htmlFor="voice-patience" className="text-subhead text-fg">Patience</label><output htmlFor="voice-patience" className="font-mono text-body text-fg">{draft !== null ? draft.toFixed(2) : reported ? current.toFixed(2) : 'Not reported'}</output></div>
        <input id="voice-patience" type="range" min={0.5} max={0.95} step={0.05} value={draft ?? (reported ? current : 0.5)} disabled={!wired || !reported || action.busy} onChange={(event) => setDraft(Number(event.target.value))} />
        <div className="flex justify-between gap-lg text-body text-fg-muted"><span>Respond sooner</span><span className="text-right">More patient</span></div>
        <p className="text-body text-fg-muted">Higher values wait longer before deciding you have finished. This setting stays where you put it; it does not adjust itself.</p>
        <div className="flex flex-wrap items-center justify-between gap-md"><span className="text-subhead text-fg">Learned adjustment</span><output className="font-mono text-body text-fg">{!reported ? 'Not reported' : typeof offset === 'number' && Number.isFinite(offset) ? `${describeCentre(current)} · ${describeOffset(offset)}` : describeCentre(current)}</output></div>
        <p className="text-body text-fg-muted">The number you set always holds; Ginu nudges this separate number around it when it cuts you off.</p>
        <div className="flex flex-wrap gap-sm">
          <Button pending={action.busy} size="touch" variant="secondary" className="inline-flex items-center justify-center gap-sm" disabled={!wired || !dirty || action.busy} onClick={() => draft !== null && action.run('set_eagerness', { value: draft }, 'Turn-taking patience updated.', () => setDraft(null))}>{action.busy ? 'Applying…' : 'Apply patience'}</Button>
          <Button size="touch" variant="ghost" className="inline-flex items-center justify-center gap-sm" disabled={!dirty || action.busy} onClick={() => setDraft(null)}>Cancel</Button>
        </div>
        <Presence>{!wired && <p className="text-body text-fg-muted">Patience changes are unavailable on this server.</p>}</Presence>
        <Feedback notice={action.notice} />
      </Card>
    </section>
    <OwnerDetection />
  </>;
}
/** What a row's echo check says, in words. The state comes from the server
 *  (`machine.audio_devices`); nothing here decides it. */
function deviceVerdict(row: MachineAudioDeviceRow): string {
  switch (row.state) {
    case 'earphones': return 'Earphones — no check needed';
    case 'speakers': return 'Speakers — no check needed';
    case 'checked': return row.coupled
      ? 'Checked — the microphone hears the speaker, so Ginu cancels the echo'
      : 'Checked — the microphone does not hear the speaker, so there is no echo to cancel';
    default: return 'Not checked for echo yet';
  }
}
/** The kind of device a row is, from what the server knows of the pair. */
function deviceKind(row: MachineAudioDeviceRow): string {
  if (row.state === 'earphones') return 'Earphones';
  if (row.state === 'speakers') return 'Speakers';
  if (row.state === 'checked') return row.coupled ? 'Speakers' : 'Earphones';
  return 'Not checked yet';
}
const DEVICE_COLUMNS: readonly TableColumn[] = [
  { label: 'Device', width: 'minmax(0, 2.4fr)', kind: 'primary' },
  { label: 'Kind', width: 'minmax(0, 1fr)' },
  { label: 'Last used', width: 'minmax(0, 1fr)' },
  { label: 'Actions', width: '18rem', kind: 'action' },
] as const;
function AudioDeviceRow({ row, canCheck, canForget }: { row: MachineAudioDeviceRow; canCheck: boolean; canForget: boolean }) {
  // `row.checking` is the server's own report that the measurement is running; the
  // local flag only covers the moment between the click and that report arriving.
  const [asking, setAsking] = useState(false), [forgetting, setForgetting] = useState(false);
  const [refusal, setRefusal] = useState('');
  const check = () => {
    setRefusal(''); setAsking(true);
    connection.act('remeasure_audio_device', { key: row.key }, (ok, why) => { setAsking(false); if (!ok) setRefusal(why || 'Could not start the check.'); });
  };
  const forget = () => {
    setRefusal(''); setForgetting(true);
    connection.act('forget_audio_device', { key: row.key }, (ok, why) => { setForgetting(false); if (!ok) setRefusal(why || 'Could not forget this device.'); });
  };
  const checking = row.checking || asking;
  const problem = refusal || row.error;
  const done = row.state !== 'unchecked';
  const pair = `${row.output.name} → ${row.input.name}`;
  return <TableRow>
    <TableCell label="Device" kind="primary">
      <div className="min-w-0 space-y-2xs">
        <p className="text-subhead text-fg">{pair}</p>
        <p className="flex items-start gap-sm text-body text-fg-muted">
          {done && !checking && <CircleCheck size={ICON.control} className="mt-px shrink-0 text-ok" aria-hidden="true" />}
          <span>{checking ? 'Checking — a short chime plays…' : deviceVerdict(row)}</span>
        </p>
        {row.state === 'checked' && row.detail && <p className="break-words font-mono text-label text-fg-faint">{row.detail}</p>}
        {!row.can_check && row.why_not && row.state !== 'earphones' && row.state !== 'speakers' && <p className="text-body text-fg-muted">{row.why_not}</p>}
        <Presence>{problem && <InlineAlert tone="error" bare className="voice-feedback">{problem}</InlineAlert>}</Presence>
      </div>
    </TableCell>
    <TableCell label="Kind"><span className="text-body text-fg">{deviceKind(row)}</span></TableCell>
    {/* the server keeps no time of use, only which pair is in use now */}
    <TableCell label="Last used"><span className={`text-body ${row.current ? 'text-fg' : 'text-fg-faint'}`}>{row.current ? 'In use now' : '—'}</span></TableCell>
    <TableCell label="Actions" kind="action">
      <div className="voice-device-actions">
        {(row.state === 'unchecked' || row.state === 'checked') && <Button pending={checking} size="touch" variant="secondary" className="inline-flex items-center justify-center gap-sm" aria-label={`${done ? 'Recheck' : 'Check for echo'}: ${pair}`}
          disabled={!canCheck || !row.can_check || forgetting} title={row.can_check ? undefined : row.why_not || undefined} onClick={check}>
          {done && <RefreshCw size={ICON.inline} aria-hidden="true" />}{checking ? 'Checking…' : done ? 'Recheck' : 'Check for echo'}
        </Button>}
        <Button pending={forgetting} size="touch" variant="ghost" className="inline-flex items-center justify-center gap-sm" aria-label={`Forget: ${pair}`}
          disabled={!canForget || !row.can_forget || checking} onClick={forget}>
          <Trash2 size={ICON.inline} aria-hidden="true" />Forget
        </Button>
      </div>
    </TableCell>
  </TableRow>;
}
function AudioDevices() {
  const devices = useMachine((s) => s.data.audio_devices);
  const machineWired = useWired({ slices: ['machine'] }).wired;
  const canCheck = useWired({ acts: ['remeasure_audio_device'] }).wired;
  const canForget = useWired({ acts: ['forget_audio_device'] }).wired;
  const rows = devices?.rows ?? [];
  return <section className="voice-section" aria-label="Echo checks">
    <header className="voice-heading"><Volume2 size={ICON.nav} className="shrink-0 text-fg-muted" aria-hidden="true" /><div className="space-y-2xs"><SectionHeader>Echo checks</SectionHeader><p className="text-body text-fg-muted">Plays a short sound through the speaker and listens whether the microphone hears it, so Ginu knows whether to cancel echo. Each speaker and microphone pair is checked once.</p></div></header>
    <Card className="space-y-sm">
      {!machineWired || !devices ? <p className="text-body text-fg-muted">Not reported by this server.</p>
        : devices.enabled === false ? <p className="text-body text-fg-muted">Echo checks are switched off on this machine.</p>
        : rows.length === 0 ? <EmptyLine>No devices reported yet</EmptyLine>
        : <Table columns={DEVICE_COLUMNS} label="Speaker and microphone pairs">{rows.map((row) => <AudioDeviceRow key={row.key} row={row} canCheck={canCheck} canForget={canForget} />)}</Table>}
      <Presence>{devices && !canCheck && <p className="text-body text-fg-muted">Checking is unavailable on this server.</p>}</Presence>
    </Card>
  </section>;
}
/** Microphone and speaker choice (device-picker plan §3.11). Over a remote
 *  connection these lists are the computer's, not the phone's — said once,
 *  steadily, at the top. */
function Devices() {
  const { choice, supported, switching, blocked, audioHome } = useAudioChoice();
  const remote = isRemoteClient();
  const fb = choice?.fallback ?? {};
  const note = remote && <p className="voice-feedback text-body text-fg-muted" role="note">These are the microphones and speakers on your computer, not this phone.</p>;
  if (!choice || !supported) return <>
    {note}
    <p className="text-body text-fg-muted">{choice ? 'This computer cannot switch devices.' : 'Not reported by this server.'}</p>
    <AudioDevices />
  </>;
  return <>
    {note}
    <section className="voice-section" aria-label="Microphone">
      <header className="voice-heading"><Mic size={ICON.nav} className="shrink-0 text-fg-muted" aria-hidden="true" /><div className="space-y-2xs"><SectionHeader>Microphone</SectionHeader><p className="text-body text-fg-muted">Choose which microphone Ginu listens to. The bar moves when it hears you.</p></div></header>
      <Card className="space-y-lg">
        <DeviceList kind="input" label="Microphone" />
        <MicMeter />
        <OwnerQuickControls />
        {fb.input && <p className="text-body text-fg-muted">{fb.input}</p>}
      </Card>
    </section>
    <section className="voice-section" aria-label="Speaker">
      <header className="voice-heading"><Volume2 size={ICON.nav} className="shrink-0 text-fg-muted" aria-hidden="true" /><div className="space-y-2xs"><SectionHeader>Speaker</SectionHeader><p className="text-body text-fg-muted">Choose where Ginu speaks, and play a test sound to hear it.</p></div></header>
      <Card className="space-y-lg">
        <DeviceList kind="output" label="Speaker" />
        <TestSpeakerButton />
        {fb.output && <p className="text-body text-fg-muted">{fb.output}</p>}
      </Card>
    </section>
    <div className="space-y-2xs" role="status">
      {switching && <p className="text-body text-fg-muted">Switching…</p>}
      {blocked && <p className="text-body text-fg-muted">{blocked}</p>}
      {audioHome === 'remote' && <p className="text-body text-fg-muted">A phone holds the audio right now, so these choices apply when it comes home.</p>}
    </div>
    <AudioDevices />
  </>;
}
const TABS = ['Speaking', 'Listening', 'Devices'] as const;
export function VoiceGroup() {
  const { wired } = useWired({ slices: ['settings'] });
  const conn = useLive((s) => s.conn);
  // `?tab=Listening` opens a tab directly — the owner-detection notice's
  // Re-record button lands here with the recording intro open.
  const [params] = useSearchParams();
  const asked = params.get('tab');
  const [tab, setTab] = useState<(typeof TABS)[number]>(TABS.find((t) => t === asked) ?? 'Speaking');
  // A link from the Devices tab (Re-record voiceprint) lands on the same route.
  const record = params.get('record');
  useEffect(() => {
    const t = TABS.find((x) => x === asked);
    if (t && record === '1') setTab(t);
  }, [asked, record]);
  return <GroupPage icon={<InfoIcon surface="voice" />} description="Pick a voice, set how it speaks, and choose what Ginu listens with."><div className="voice-screen">
    {!wired ? <NotWired what={`voice settings${conn === 'live' ? '' : ` (${conn})`}`} /> : <>
      <div className="voice-tabs"><Segmented variant="underline" options={TABS} value={tab} onChange={setTab} tabs={{ id: 'voice', label: 'Voice settings' }} /></div>
      <div className="vori-tab-stack">{TABS.map((name) => <div key={name} id={`voice-panel-${name}`} role="tabpanel" aria-labelledby={`voice-tab-${name}`} hidden={name !== tab} className="voice-panel vori-tab" tabIndex={0}>
        {name === 'Speaking' ? <><VoicePicker /><Speech /></> : name === 'Listening' ? <Listening /> : <Devices />}
      </div>)}</div>
    </>}
  </div></GroupPage>;
}
