import { InlineAlert } from '../../components/InlineAlert';
import { Card } from '../../components/Card';
import { SectionHeader } from '../../components/Header';
import { Presence } from '../../components/Presence';
import { Button } from '../../components/Button';
import { Dropdown } from '../../components/Dropdown';
import { DisconnectConfirm } from '../../components/DisconnectConfirm';
/** Existing /remote commands with explicit waiting, connected and recovery states. */
import { useEffect, useRef, useState } from 'react';
import type { ActName, ActParams } from 'vori-types';
import { Clock3, Link2, Smartphone, TriangleAlert, Unplug } from 'lucide-react';
import { ago, remaining } from '../../app/format';
import { ACCOUNT_STATUS, useAccount } from '../../account/account';
import { SignInDoors } from '../../account/SignInDoors';
import { NotWired } from '../../components/NotWired';
import { TimeDuration } from '../../components/TimeDuration';
import { connection } from '../../connection/connection';
import { formatMinutes, MAX_MINUTES, MIN_MINUTES, PRESETS, RANGE_HINT, toBackendArg } from '../../remote/duration';
import { ComponentRenderer } from '../../scratchpad/renderers';
import { useLive } from '../../store/live';
import { useSession } from '../../store/slices';
import { useWired } from '../../store/wired';
import { Tag } from '../../components/Tag';
import { ICON } from '../../components/icons'

/** How long the panel waits for the backend's `off` after an accepted disconnect before re-reading state. */
const ENDING_RECHECK_MS = 6000;
const initialMinutes = (): number => PRESETS[1].minutes;
function DurationFields({ minutes, onChange, disabled, id }: { minutes: number; onChange: (minutes: number) => void; disabled: boolean; id: string }) {
  return <div className="connections-duration">
    <div className="connections-duration-fields">
      <label className="connections-field text-body text-fg">Duration<Dropdown aria-label={`${id} duration`} size="touch" mono value={String(minutes)} disabled={disabled} onChange={(next) => onChange(Number(next))} options={PRESETS.map((preset) => ({ value: String(preset.minutes), label: preset.label }))} /></label>
      <div className="connections-field text-body text-fg">Custom duration<TimeDuration id={id} totalMinutes={minutes} onChange={onChange} minMinutes={MIN_MINUTES} maxMinutes={MAX_MINUTES} disabled={disabled} /></div>
    </div>
    <p className="text-body text-fg-muted">{RANGE_HINT}. {formatMinutes(minutes)} selected.</p>
  </div>;
}
function useRemoteAction() {
  const lock = useRef(false), [busy, setBusy] = useState(false), [error, setError] = useState('');
  const [operation, setOperation] = useState('');
  // One act at a time per panel. A call that finds the lock held is refused
  // OUT LOUD: a silent return left the Disconnect dialog pending forever, so
  // `failed` always hears about it.
  const send = <K extends ActName>(op: string, name: K, payload: ActParams[K], done?: () => void, failed?: (why: string) => void) => {
    if (lock.current) { failed?.('Another change is still in progress. Try again in a moment.'); return; }
    setOperation(op);
    lock.current = true; setBusy(true); setError('');
    connection.act(name, payload, (ok, why) => {
      lock.current = false; setBusy(false);
      if (ok) done?.(); else { const message = why || 'Could not update the remote connection. Try again.'; setError(message); failed?.(message); }
    });
  };
  const run = (arg: string, done?: () => void, failed?: (why: string) => void) => send(arg, 'session_command', { name: 'remote', arg }, done, failed);
  // The same act the phone's Disconnect sends: the backend only queues the
  // teardown and acks, so it never holds the socket's reader thread.
  // `session_command remote off` is the fallback for a backend without it.
  const disconnect = (viaAct: boolean, done?: () => void, failed?: (why: string) => void) =>
    viaAct ? send('off', 'remote_disconnect', {}, done, failed) : run('off', done, failed);
  return { busy, run, disconnect, error, operation };
}
function ActionError({ error }: { error: string }) { return error ? <InlineAlert tone="error" bare className="connections-feedback">{error}</InlineAlert> : null; }
/** Remote access needs an account session on this Mac (enrol.py trades it
 *  for the relay credential) — a refusal the backend used to only print as
 *  a notice, never as `ok: false`, so the panel had no way to show it
 *  before the person pressed Open and watched it silently do nothing
 *  (`vori/session.py`'s `_cmd_remote` now raises `RemoteRefused` instead).
 *  This gate is the preventive half: known signed-out up front, so nobody
 *  reaches that refusal at all. Every other control stays unrendered — not
 *  merely disabled — while this is showing. */
function SignedOutGate({ account }: { account: ReturnType<typeof useAccount> }) {
  return <Card className="connections-signedout">
    <div className="connections-remote-intro">
      <span className="connections-symbol" aria-hidden="true"><Smartphone size={24} strokeWidth={1.5} /></span>
      <h3 className="text-subhead text-fg">Take this session with you</h3>
      <p className="text-body text-fg-muted">Remote access needs you signed in to Ginu</p>
      <SignInDoors account={account} />
      <ActionError error={account.error} />
    </div>
  </Card>;
}
function NoSession({ wired, burned, onOpened }: { wired: boolean; burned: boolean; onOpened: (minutes: number) => void }) {
  const [minutes, setMinutes] = useState(initialMinutes), action = useRemoteAction();
  return <Card className="connections-open">
    <div className="connections-remote-intro"><span className="connections-symbol" aria-hidden="true"><Smartphone size={24} strokeWidth={1.5} /></span><h3 className="text-subhead text-fg">{burned ? 'Open a fresh connection' : 'Take this session with you'}</h3><p className="text-body text-fg-muted">{burned ? 'The previous pairing window was closed after too many incorrect codes. It cannot be reused.' : 'Pair a phone to continue the conversation away from this computer. Choose how long access should last.'}</p><Tag>{burned ? 'Pairing window closed' : 'No phone connected'}</Tag></div>
    <form className="connections-remote-form" onSubmit={(event) => { event.preventDefault(); if (wired && !action.busy) action.run(toBackendArg(minutes), () => onOpened(minutes)); }}>
      <DurationFields minutes={minutes} onChange={setMinutes} disabled={!wired || action.busy} id="Open" />
      <Button pending={action.busy} size="touch" variant="secondary" className="inline-flex items-center justify-center gap-sm" disabled={!wired || action.busy} type="submit"><Link2 size={ICON.control} aria-hidden="true" />{action.busy ? 'Opening…' : 'Open connection'}</Button>
      <Presence>{!wired && <p className="text-body text-fg-muted">Remote controls are unavailable on this server.</p>}</Presence>
      <ActionError error={action.error} />
    </form>
  </Card>;
}
function Waiting({ openedMinutes, url, passcode, wired }: { openedMinutes: number | null; url: string; passcode: string; wired: boolean }) {
  const action = useRemoteAction();
  return <Card className="connections-waiting">
    <div className="hidden min-w-0 md:block connections-qr"><ComponentRenderer obj={{ type: 'qr', url }} /></div>
    <div className="connections-remote-form">
      <Tag>Ready to pair</Tag>
      <h3 className="text-heading text-fg">Scan to continue on your phone</h3>
      <p className="text-body text-fg-muted">{openedMinutes !== null ? `Access lasts up to ${formatMinutes(openedMinutes)} after the phone connects.` : 'Scan the code with your phone’s camera.'}</p>
      <p className="text-body text-fg-muted md:hidden">The QR is shown on this computer or a wider window. Scan it there with the phone you want to connect.</p>
      <div className="connections-passcode"><span className="font-mono text-label text-fg-muted">Passcode</span><strong className="font-mono text-title font-medium text-fg">{passcode}</strong></div>
      <p className="text-body text-fg-muted">The code disappears after connection or when the pairing window expires.</p>
      <Button pending={action.busy} size="touch" variant="ghost" className="inline-flex items-center justify-center gap-sm" disabled={!wired || action.busy} onClick={() => action.run('off')}><Unplug size={ICON.control} aria-hidden="true" />{action.busy ? 'Closing…' : 'Close pairing window'}</Button>
      <ActionError error={action.error} />
    </div>
  </Card>;
}
function Active({ wired, viaAct, capability, dropped, remainingS, observedAt }: { wired: boolean; viaAct: boolean; capability: string; dropped: boolean; remainingS: number; observedAt: number | null }) {
  const [minutes, setMinutes] = useState(initialMinutes), action = useRemoteAction();
  const [confirming, setConfirming] = useState(false);
  // Set when the backend has accepted the disconnect. The panel then waits
  // for the pushed `off`; if that never arrives the page re-reads the whole
  // state rather than keep showing a connection the backend no longer has.
  const [ending, setEnding] = useState(false);
  useEffect(() => {
    if (!ending) return;
    const timer = setTimeout(() => { connection.resync(); setEnding(false); }, ENDING_RECHECK_MS);
    return () => clearTimeout(timer);
  }, [ending]);
  const busy = action.busy || ending;
  return <Card className="connections-active">
    <div className="connections-session-heading"><span className="connections-symbol" aria-hidden="true"><Smartphone size={24} strokeWidth={1.5} /></span><div className="space-y-2xs"><h3 className="text-heading text-fg">{dropped ? 'Waiting for the phone to reconnect' : 'Your phone is connected'}</h3><p className="text-body text-fg-muted">{capability === 'audio_only' ? 'Audio-only connection' : capability === 'display' ? 'Display and audio connection' : 'Phone connection'}{dropped ? ' · the session is being held for reconnection.' : ' · continue from your phone.'}</p></div></div>
    <dl className="connections-session-facts"><div><dt className="font-mono text-label text-fg-muted">Time remaining</dt><dd className="font-mono text-heading text-fg">{remainingS > 0 ? remaining(remainingS) : 'Not reported'}</dd></div><div><dt className="font-mono text-label text-fg-muted">Observed on this page</dt><dd className="text-body text-fg">{observedAt !== null ? ago(observedAt) : 'Just now'}</dd><dd className="text-body text-fg-muted">When this page first saw the connection.</dd></div></dl>
    <form className="connections-extend" onSubmit={(event) => { event.preventDefault(); if (wired && !action.busy) action.run(`extend ${toBackendArg(minutes)}`); }}>
      <div className="space-y-2xs"><h4 className="text-subhead text-fg">Need more time?</h4><p className="text-body text-fg-muted">Extend access, or disconnect to end it now.</p></div>
      <DurationFields minutes={minutes} onChange={setMinutes} disabled={!wired || action.busy} id="Extend" />
      <div className="connections-actions"><Button pending={action.busy && action.operation.startsWith('extend ')} size="touch" variant="secondary" className="inline-flex items-center justify-center gap-sm" type="submit" disabled={!wired || action.busy}><Clock3 size={ICON.control} aria-hidden="true" />Extend</Button><Button pending={busy && action.operation === 'off'} size="touch" variant="danger" className="inline-flex items-center justify-center gap-sm" type="button" disabled={!wired || busy} onClick={() => setConfirming(true)}><Unplug size={ICON.control} aria-hidden="true" />Disconnect</Button></div>
      <Presence>{!wired && <p className="text-body text-fg-muted">Remote controls are unavailable on this server.</p>}</Presence>
      <Presence>{action.busy && <p role="status" className="text-body text-fg-muted">Updating connection…</p>}</Presence>
      <Presence>{ending && <p role="status" className="text-body text-fg-muted">Ending the connection…</p>}</Presence>
      <ActionError error={action.error} />
    </form>
    {/* Outside the Extend form: Modal is not a portal, so inside it the
        dialog's Enter also submitted Extend. */}
    <DisconnectConfirm open={confirming} onClose={() => setConfirming(false)} onConfirm={() => new Promise<void>((resolve, reject) => action.disconnect(viaAct, () => { setEnding(true); resolve(); }, (why) => reject(new Error(why))))} />
  </Card>;
}
export function RemoteConnections() {
  const remote = useSession((s) => s.data.remote) ?? { state: '', capability: '', remaining_s: 0 };
  const available = useWired({ slices: ['session'] }).wired;
  const pairing = useLive((s) => s.pairing), wired = useWired({ acts: ['session_command'] }).wired;
  const viaAct = useWired({ acts: ['remote_disconnect'] }).wired;
  const account = useAccount();
  // The `unreachable` view means the host *is* signed in but could not read
  // ginu.ai for the doors list (account.ts's own reading) — enrol.py's
  // account session is unaffected by that, so remote access still works.
  const signedIn = account.view.kind === 'signed-in' || account.view.kind === 'unreachable';
  // The gate is for a host that ANSWERED "signed out" and offers a way in.
  // A host that can't say (account.status unserved) or has no door to offer
  // is not thereby signed out: remote access rides the relay credential
  // enrol.py saved the first time, not a live account session, and a
  // refusal from Open is shown below it anyway. A boot fault
  // left sign-in unserved, the page read that as signed out, and this gate
  // locked a Mac that was already enrolled out of remote access.
  const statusServed = useWired({ queries: [ACCOUNT_STATUS] }).wired;
  const gated = statusServed && !signedIn && (account.canSignIn || account.canEmailSignIn);
  const [observedAt, setObservedAt] = useState<number | null>(null), wasConnected = useRef(false);
  const [openedMinutes, setOpenedMinutes] = useState<number | null>(null);
  const previousPairing = useRef<string | undefined>(undefined);
  useEffect(() => {
    if (!pairing?.url || (previousPairing.current && previousPairing.current !== pairing.url)) setOpenedMinutes(null);
    previousPairing.current = pairing?.url;
  }, [pairing?.url]);
  const connected = remote.state === 'connected' || remote.state === 'dropped';
  useEffect(() => { if (connected && !wasConnected.current) setObservedAt(Date.now() / 1000); if (!connected) setObservedAt(null); wasConnected.current = connected; }, [connected]);
  const view = connected ? 'active' : remote.state === 'burned' ? 'none' : pairing?.url ? 'waiting' : 'none';
  // A window already open, or a phone already on, is shown whatever the
  // account says: the pairing exists, and hiding its QR helps nobody.
  const showGate = gated && view === 'none';
  return <section className="connections-remote" aria-label="Remote connections">
    <header className="connections-heading"><Smartphone size={ICON.nav} className="shrink-0 text-fg-muted" aria-hidden="true" /><div className="space-y-2xs"><SectionHeader>Remote connections</SectionHeader><p className="text-body text-fg-muted">Run this session from your phone.</p></div></header>
    <Presence>{remote.relay_health?.state === 'degraded' && <p role="status" className="connections-feedback text-body text-fg-muted"><TriangleAlert size={ICON.control} className="shrink-0" aria-hidden="true" />Relay connection needs attention{remote.relay_health.reason ? `: ${remote.relay_health.reason}` : '.'}</p>}</Presence>
    <div className="connections-remote-view" key={showGate ? 'signed-out' : view}>
      {!available ? <NotWired what="remote connections" /> : showGate ? <SignedOutGate account={account} /> : <>
      {view === 'none' && <NoSession wired={wired} burned={remote.state === 'burned'} onOpened={setOpenedMinutes} />}
      {view === 'waiting' && <Waiting openedMinutes={openedMinutes} url={pairing!.url ?? ''} passcode={pairing!.passcode ?? 'Not reported'} wired={wired} />}
      {view === 'active' && <Active wired={wired} viaAct={viaAct} capability={remote.capability} dropped={remote.state === 'dropped'} remainingS={remote.remaining_s} observedAt={observedAt} />}
    </>}
    </div>
  </section>;
}
