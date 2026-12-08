import { optimisticAct, useControlOverlay } from './pendingAction';
import { PendingButton } from './PendingButton';
import { STRIP_BTN, MUTED_FILL, DESK_BORDER, PAUSED_BORDER } from './stripButton';
/**
 * VoiceBar (export §2b): the face is the meter. It floats, always present
 * except on Home (its controls live on the conversation input row there).
 * Below md it does not exist: a phone has the voice strip docked above the
 * tab bar instead (VoiceStrip.tsx), which shares MuteButtons and ConnBadge
 * from here. Muted: static face, struck MIC.
 * Acts: mic_mute · speaker_mute.
 */

import { GripVertical, MessageSquare, Mic, MicOff, Pause, Play, SlidersHorizontal, Volume2, VolumeX, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { Conversation } from '../screens/home/Conversation';
import { InputRow } from './InputRow';
import { useShellStatus } from '../app/Loading';
import { Link, useLocation } from 'react-router-dom';
import { DeviceList } from '../audio/DeviceList';
import { MicMeter } from '../audio/MicMeter';
import { OwnerQuickControls } from '../screens/settings/OwnerQuickControls';
import { useAudioChoice } from '../audio/useAudioChoice';
import { isRemoteClient } from '../remote/connect';
import { AnchoredPopover } from './AnchoredPopover';
import { phaseClass, usePresence } from '../app/motion';
import { useIsDesktop } from '../app/useBreakpoint';
import { connection } from '../connection/connection';
import { micIsMuted, useSession } from '../store/slices';
import { useLive } from '../store/live';
import { useView } from '../store/view';
import { useWired } from '../store/wired';
import { Button } from './Button';
import { IncognitoToggle } from './Incognito';
import { CloseButton } from './CloseButton';
import { Face, Plinth, STATE_WORD, stateColorVar } from './Face';
import { Tooltip } from './Tooltip';
import { useDisplayActivity } from './useDisplayActivity';
import { StatusDot } from './StatusDot';
import { Divider, ROW_RULE } from './Divider';
import { ICON } from './icons'

/** "held 42m": how long the pause has run, as a fact beside the button —
 *  not a warning, not a colour change — so an hours-long pause reads as
 *  deliberate rather than stuck (pause-spec §5.1). */
function heldFor(sinceWall: number, nowMs: number): string {
  const s = Math.max(0, Math.floor(nowMs / 1000 - sinceWall));
  if (s < 60) return `held ${s}s`;
  if (s < 3600) return `held ${Math.floor(s / 60)}m`;
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return `held ${h}h ${String(m).padStart(2, '0')}m`;
}

/**
 * The quick device picker (plan D2): a sliders icon beside the mute buttons that
 * opens the microphone and speaker lists. Absent when the act is unwired, the
 * platform cannot choose (D7), or this client is a phone — the picker only
 * ever changes the computer's devices. The meter mounts with the popover and
 * goes with it.
 */
function DevicePicker({ size }: { size: number }) {
  const { choice, supported, wired } = useAudioChoice();
  const [open, setOpen] = useState(false);
  const anchor = useRef<HTMLButtonElement>(null);
  if (isRemoteClient() || !wired || !supported) return null;
  const fellBack = !!(choice?.fallback?.input || choice?.fallback?.output);
  return (
    <>
      <button
        ref={anchor}
        type="button"
        aria-label="choose microphone and speaker"
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="vori-tap-min relative rounded-sm border border-line p-lg text-fg-muted transition hover:text-fg md:p-sm"
      >
        <SlidersHorizontal size={size} />
        {fellBack && <StatusDot data-testid="device-fallback-dot" color="accent"
          className="absolute right-1 top-1" />}
      </button>
      <AnchoredPopover anchor={anchor} open={open} onClose={() => setOpen(false)} minWidth={260}>
        <div role="dialog" aria-label="Sound devices" className="w-72 space-y-md p-md">
          <div className={`[&>*]:py-md [&>:first-child]:pt-0 [&>:last-child]:pb-0 ${ROW_RULE.between}`}>
            <section className="space-y-sm">
              <h3 className="font-mono text-label uppercase text-fg-faint">Microphone</h3>
              <MicMeter />
              <DeviceList kind="input" label="Microphone" />
            </section>
            <OwnerQuickControls withToggle onNavigate={() => setOpen(false)} />
            <section className="space-y-sm">
              <h3 className="font-mono text-label uppercase text-fg-faint">Speaker</h3>
              <DeviceList kind="output" label="Speaker" />
          </section>
          </div>
          <Link to="/settings/voice?tab=Devices" onClick={() => setOpen(false)}
                className="block text-label text-fg-muted underline transition hover:text-fg">
            Sound settings
          </Link>
        </div>
      </AnchoredPopover>
    </>
  );
}

/** `devices={false}` drops the sliders picker: the strip on a phone is exactly
 *  mic, speaker and pause, and the picker lives under Settings › Voice. */
export function MuteButtons({ size = ICON.control, devices = true }: {
  size?: number; devices?: boolean;
}) {
  const session = useSession((s) => s.data);
  const micWired = useWired({ acts: ['mic_mute'] });
  const outWired = useWired({ acts: ['speaker_mute'] });
  const pauseWired = useWired({ acts: ['pause'] });
  const incognitoWired = useWired({ acts: ['session_command'] });
  // A divider only sits between two controls, never after the last one.
  const somethingAfterSpeaker = incognitoWired.wired || pauseWired.wired;
  // The third switch (pause-spec §5.1). `paused` is absent on a server
  // older than the pause build — read as false, never dereferenced.
  // F6: a tap's intended value draws at once, ahead of the Mac's word.
  const overlay = useControlOverlay();
  const paused = (overlay.paused ?? session.paused) === true;
  // A DISPLAY override, not a state one: while paused nothing is heard and
  // nothing is spoken whatever the two booleans underneath say, so both
  // glyphs render "off" — and snap back to the real values the moment
  // pause clears, because those values were never written.
  const micHeld = overlay.mic_muted ?? micIsMuted(session);
  const speakerHeld = overlay.speaker_muted ?? session.speaker_muted;
  // F8: a link with no tick for 2 s dims the controls — still tappable
  // (the tap is queued/optimistic), just honest that it may not land.
  const stale = useLive((s) => s.staleS !== null);
  const micMuted = paused || micHeld;
  const speakerOff = paused || speakerHeld;
  const isDesktop = useIsDesktop();

  // the elapsed string ticks once a second while paused; nothing runs otherwise
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!paused) return;
    setNow(Date.now());
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [paused]);

  return (
    <span className={`inline-flex items-center gap-2xs transition-opacity${stale ? ' opacity-50' : ''}`}
          data-stale={stale ? 'true' : undefined}>
      <PendingButton
        aria-label={micMuted ? 'unmute microphone' : 'mute microphone'}
        disabled={!micWired.wired}
        pending={overlay.mic_muted !== undefined}
        liveWhilePending
        onClick={() => optimisticAct('mic_mute', 'mic_muted', !micMuted)}
        // p-lg below md: a real, visible grow of the tap target on phone
        // widths — vori-tap-min's invisible 44px zone already covers the
        // platform minimum, but the visible button itself was still small
        // enough on a real phone to miss. md: puts it straight back to the
        // desktop size.
        className={`${STRIP_BTN} ${DESK_BORDER} disabled:cursor-not-allowed disabled:text-fg-faint${micMuted ? MUTED_FILL : ''}`}
      >
        {micMuted ? <MicOff size={size} style={{ color: 'var(--muted)' }} /> : <Mic size={size} />}
      </PendingButton>
      {!isDesktop && <Divider placement="bar" />}
      <PendingButton
        aria-label={speakerHeld ? 'unmute speaker' : 'mute speaker'}
        disabled={!outWired.wired}
        pending={overlay.speaker_muted !== undefined}
        liveWhilePending
        onClick={() => optimisticAct('speaker_mute', 'speaker_muted', !speakerHeld)}
        className={`${STRIP_BTN} ${DESK_BORDER} disabled:cursor-not-allowed disabled:text-fg-faint${speakerOff ? MUTED_FILL : ''}`}
      >
        {speakerOff
          ? <VolumeX size={size} style={{ color: 'var(--muted)' }} />
          : <Volume2 size={size} />}
      </PendingButton>
      {!isDesktop && somethingAfterSpeaker && <Divider placement="bar" />}
      {devices && <DevicePicker size={size} />}
      <IncognitoToggle size={size} className={`${STRIP_BTN} ${DESK_BORDER}`} />
      {/* Pause/Play, not CirclePause — StatusPill already spends that one
          on a blocked task. Accent while active: it is the one control
          actually toggled; the two beside it are only reflecting it. */}
      {pauseWired.wired && (
        <PendingButton
          aria-label={paused ? 'unpause — resume the conversation' : 'pause — hold the conversation'}
          pending={overlay.paused !== undefined}
          liveWhilePending
          onClick={() => optimisticAct('pause', 'paused', !paused)}
          className={`${STRIP_BTN} ${paused ? PAUSED_BORDER : DESK_BORDER}`}
          style={paused ? { color: 'var(--accent)' } : undefined}
        >
          {paused ? <Play size={size} /> : <Pause size={size} />}
        </PendingButton>
      )}
      {paused && (
        <span className="font-mono text-label text-fg-muted" style={{ whiteSpace: 'nowrap' }}>
          {heldFor(session.paused_since ?? 0, now)}
        </span>
      )}
    </span>
  );
}

/**
 * The live badge says "syncing" while slices catch up and nothing else.
 * It used to also print the link's lag ("link slow · 15 s behind", from
 * `session.remote.link.behind_s`) and the phone's own staleness
 * ("stale · 5s"). Neither told anyone what to do, `behind_s` counts the
 * whole push backlog rather than voice or chat, and the extra text grew
 * the docked strip. Both measurements stay in the stores
 * (`session.remote.link`, `useLive.staleS`) and the controls still dim
 * when stale; they are just not printed.
 */
export function liveBadgeText(syncing: string[]): string | null {
  return syncing.length ? 'syncing' : null;
}

/**
 * The connection's one word, in the top bar's status slot — and, since
 * state-sync, the small non-blocking "syncing" beside it.
 *
 * No banner and no scrim: the audio opens the moment the connection is up, the
 * app is interactive from channel-open, and a small status somewhere at
 * the top says the state is still catching up. This is that status. It
 * takes no input focus, occupies no modal space, and renders nothing at
 * all in the normal case — which, after the diff protocol, is almost
 * always, because a reconnect now carries about 5 KB.
 *
 */
function useWakeRetry() {
  const conn = useLive((s) => s.conn);
  const [pending, setPending] = useState(false);
  useEffect(() => {
    if (conn === 'live' || conn === 'unreachable' || conn === 'ended') setPending(false);
  }, [conn]);
  const retry = () => {
    connection.wake();
    const next = useLive.getState().conn;
    setPending(next === 'connecting' || next === 'reconnecting' || next === 'syncing');
  };
  return { pending, retry };
}

export function ConnBadge() {
  const wake = useWakeRetry();
  const conn = useLive((s) => s.conn);
  const queued = useLive((s) => s.queuedActs);
  const syncing = useLive((s) => s.syncingSlices);
  if (conn === 'live') {
    const text = liveBadgeText(syncing);
    if (!text) return null;
    return (
      <span className="font-mono text-label uppercase text-fg-muted" title={`catching up: ${syncing.join(', ')}`}>
        {text}
      </span>
    );
  }
  return (
    <span className="min-w-0 truncate font-mono text-label uppercase text-fg-muted">
      {conn}
      {queued > 0 ? ` · ${queued} queued` : ''}
      {(conn === 'unreachable' || wake.pending) && (
        <PendingButton pending={wake.pending}
          onClick={wake.retry}
          className="vori-tap-min ml-sm rounded-sm border border-line px-xs text-label text-fg"
        >
          retry
        </PendingButton>
      )}
    </span>
  );
}

/**
 * Machine unreachable, per the export frame: full-screen honest state —
 * ✕‿✕ in muted red, the machine named, Retry primary, and (when a saved
 * machine is active) Stay on the default as the way back. A context
 * switch, not a dropdown change.
 *
 * The largest visual change in the app used to be the only one with no
 * motion at all — a bare `if (conn !== 'unreachable') return null` snapped
 * the whole screen in and out (motion audit A6). `active`/`machines` don't
 * depend on `conn`, so there's no stale-content problem on the way out —
 * opacity only, no transform needed for a full-bleed takeover. */
export function UnreachableOverlay() {
  const wake = useWakeRetry();
  const conn = useLive((s) => s.conn);
  const machines = useView((s) => s.machines);
  const active = useView((s) => s.activeMachine);
  const set = useView((s) => s.set);
  // Desktop only (`null` in a browser tab or on a phone) — the one place a
  // crashed session gets to say why instead of just going quiet.
  const shell = useShellStatus();
  // `'gate'`/`'starting'` mean the backend has never been confirmed up on
  // this span — the Prereqs/Gate screen owns the window until it is, and a
  // watchdog timeout there is the ordinary shape of still-starting-up, not
  // news (prereqflip). A supervisor restart mid-crash-loop reads `'starting'`
  // again too, so this stays off for the whole loop rather than flickering
  // on between respawns. Only `'ready'` (a backend that was actually
  // promised) or `'failed'` (never coming back on its own) is real news; a
  // browser tab with no shell at all (`null`) keeps today's behaviour.
  const expectedUp = shell === null || shell.stage === 'ready' || shell.stage === 'failed';
  const presence = usePresence((conn === 'unreachable' || wake.pending) && expectedUp, true);
  if (!presence.mounted) return null;

  const name = active ? machines.find((machine) => machine.id === active)?.name || 'Saved machine' : 'this machine';
  return (
    <div
      ref={presence.ref}
      className={`fixed inset-0 z-50 flex flex-col items-center justify-center gap-lg bg-bg px-2xl ${phaseClass('fade', presence.phase, presence.instant)}`}
    >
      <span
        className="font-mono text-title font-semibold leading-none"
        style={{ color: 'var(--muted)' }}
      >
        ✕‿✕
      </span>
      {/* `scripts/verify-connections.mjs` waits for this exact string —
          keep it verbatim; the crash reason is a separate line below. */}
      <span className="text-center font-mono text-body text-fg-muted">{name} unreachable</span>
      {shell?.stage === 'failed' && shell.failure && (
        <span className="max-w-md text-center text-body" style={{ color: 'var(--error)' }}>
          the session stopped — {shell.failure.reason}
        </span>
      )}
      <div className="flex gap-sm">
        <Button pending={wake.pending} variant="primary" onClick={wake.retry}>Retry</Button>
        {active !== '' && (
          <Button
            variant="secondary"
            onClick={() => {
              set({ activeMachine: '' });
              location.reload();
            }}
          >
            Stay on this machine
          </Button>
        )}
      </div>
      {machines.length === 0 && active === '' && (
        <span className="max-w-sm text-center font-mono text-body text-fg-faint">
          retrying in the background — anything you do now is sent when it's back, but speech isn't queued
        </span>
      )}
    </div>
  );
}

export function VoiceBar() {
  const { pathname } = useLocation();
  const sessionV = useSession((s) => s.version);
  const displayActivity = useDisplayActivity();

  // Closed until the user asks. The bar is a status light first; the conversation
  // is a thing you open, not a thing that sits over your work.
  const [chatOpen, setChatOpen] = useState(false);
  const pos = useView((s) => s.voiceBarPos);
  const setView = useView((s) => s.set);
  const isDesktop = useIsDesktop();
  const barRef = useRef<HTMLDivElement | null>(null);
  const drag = useRef<{ dx: number; dy: number } | null>(null);

  // Grab where the user grabbed it: the pointer keeps its offset inside the pill,
  // so the bar does not jump its own corner under the cursor on the first
  // move. Clamped to the viewport on the way, because a bar dragged off the
  // edge is a bar with no way back.
  const onGrab = (e: React.PointerEvent) => {
    if (!isDesktop) return;
    const el = barRef.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    drag.current = { dx: e.clientX - r.left, dy: e.clientY - r.top };
    const move = (ev: PointerEvent) => {
      const d = drag.current;
      if (!d || !barRef.current) return;
      const b = barRef.current.getBoundingClientRect();
      const x = Math.min(Math.max(0, ev.clientX - d.dx), window.innerWidth - b.width);
      const y = Math.min(Math.max(0, ev.clientY - d.dy), window.innerHeight - b.height);
      setView({ voiceBarPos: { x, y } });
    };
    const up = () => {
      drag.current = null;
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', up);
    };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', up);
  };

  // A remembered position outlives the window it was chosen in. Shrink the
  // browser and the bar would otherwise sit off-screen with its handle out
  // of reach, so it is pulled back inside whenever the viewport changes.
  // …and never below md (mobile-view task 14): the bar is docked there and
  // the position unused, so reclamping it to a phone viewport would only
  // overwrite the desktop spot the user chose with one that fits a phone.
  useEffect(() => {
    if (!pos || !isDesktop) return;
    const clamp = () => {
      const el = barRef.current;
      if (!el) return;
      // the resize that crosses below md fires this listener before React
      // has re-rendered to remove it — ask the breakpoint at event time
      if (!matchMedia('(min-width: 768px)').matches) return;
      const b = el.getBoundingClientRect();
      const x = Math.min(Math.max(0, pos.x), Math.max(0, window.innerWidth - b.width));
      const y = Math.min(Math.max(0, pos.y), Math.max(0, window.innerHeight - b.height));
      if (x !== pos.x || y !== pos.y) setView({ voiceBarPos: { x, y } });
    };
    window.addEventListener('resize', clamp);
    clamp();
    return () => window.removeEventListener('resize', clamp);
  }, [pos, setView, isDesktop]);

  // A panel sized for a desktop corner becomes most of a phone screen, so
  // crossing INTO narrow closes it — a surface that covers the thing the user
  // navigated to is worse than no surface. Only the crossing closes it: the user
  // can still open it by hand on a phone and it stays open until the user says
  // otherwise. Nothing reopens it on the way back to wide, either.
  useEffect(() => {
    const q = matchMedia('(min-width: 768px)');
    const onChange = () => { if (!q.matches) setChatOpen(false); };
    q.addEventListener('change', onChange);
    return () => q.removeEventListener('change', onChange);
  }, []);

  // Above by default; below when the bar sits too high for the panel to fit
  const [flipDown, setFlipDown] = useState(false);
  const [barWidth, setBarWidth] = useState(0);
  // This used to read barRef.current inside an empty-dependency effect,
  // which runs exactly once, at first mount. Home returns null above, so a
  // session that starts on Home mounts this component against a ref that
  // is still empty — the effect bails and, because its deps never change,
  // never runs again. Navigate to any other screen afterward and the
  // ResizeObserver is never attached: barWidth sits at 0 forever, and the
  // panel below falls back to sizing itself off its own content, which is
  // exactly what let a nowrap partial stretch it wide.
  //
  // A callback ref makes "the node just mounted" the trigger instead of
  // "the component just mounted" — it fires on every mount, on every
  // route, not only the first one, so it cannot go quiet like this again.
  const [barNode, setBarNode] = useState<HTMLDivElement | null>(null);
  const setBarRef = (el: HTMLDivElement | null) => {
    barRef.current = el;
    setBarNode(el);
  };
  useEffect(() => {
    if (!barNode) return;
    // the pill's own width, so the chat panel below can match it exactly
    // (barWidth, read below). Below md the island is summoned rather than
    // docked (onebar) — it is an overlay like the scratchpad
    // sheet and the attention panel, so nothing reserves space for it.
    const measure = () => setBarWidth(barNode.getBoundingClientRect().width);
    const ro = new ResizeObserver(measure);
    ro.observe(barNode);
    measure();
    return () => ro.disconnect();
  }, [barNode]);
  // How far up from the bottom of the window the pill reaches, published as
  // `--voice-pill-clear` so a pane that scrolls beneath it (the Backlog's
  // reading pane) can leave that much room under its last control. Only while
  // the pill is on screen: unmounting, Home and a phone remove it. Page reads
  // `--space-voice-bar` (same measure, zero when the pill is dragged away from
  // the bottom edge) so the last row of any page can scroll clear of it.
  useEffect(() => {
    if (!barNode) return;
    const root = document.documentElement;
    const publish = () => {
      const top = barNode.getBoundingClientRect().top;
      const clear = Math.max(0, Math.round(window.innerHeight - top));
      root.style.setProperty('--voice-pill-clear', `${clear}px`);
      // The room a page keeps under its last row. Only while the pill is
      // parked near the bottom edge (the corner, or dragged along it): a pill
      // dragged up the screen covers nothing a bottom inset would uncover.
      const nearBottom = window.innerHeight - barNode.getBoundingClientRect().bottom <= 48;
      root.style.setProperty('--space-voice-bar', nearBottom ? `${clear}px` : '0px');
    };
    const ro = new ResizeObserver(publish);
    ro.observe(barNode);
    window.addEventListener('resize', publish);
    publish();
    return () => {
      ro.disconnect();
      window.removeEventListener('resize', publish);
      root.style.removeProperty('--voice-pill-clear');
      root.style.removeProperty('--space-voice-bar');
    };
  }, [barNode, pos]);
  useEffect(() => {
    if (!chatOpen) return;
    const decide = () => {
      const el = barRef.current;
      if (!el) return;
      setFlipDown(el.getBoundingClientRect().top < Math.min(448, window.innerHeight * 0.6) + 16);
    };
    decide();
    window.addEventListener('resize', decide);
    return () => window.removeEventListener('resize', decide);
  }, [chatOpen, pos]);

  // Chosen by width, not hidden: a phone gets VoiceStrip instead and this
  // component draws nothing there.
  if (sessionV < 0 || !isDesktop) return null;
  // Home carries the same controls on the conversation input row — no
  // duplicate floating bar there (design decision from the canvas session).
  if (pathname === '/') return null;

  const barClass = 'pointer-events-auto fixed z-40 flex items-center gap-sm rounded-pill border border-line bg-overlay py-2xs pl-xs pr-md shadow-elev-overlay md:py-sm';

  return (
    <div
      ref={setBarRef}
      className={barClass}
      // the corner, or wherever the user dragged it
      style={pos ? { left: pos.x, top: pos.y, right: 'auto', bottom: 'auto' } : { right: 16, bottom: 16 }}
    >
      {/* Its own handle, not the whole pill: every other thing in here is a
          button, and a bar you drag by its buttons is a bar that mutes you
          by accident. Double-click sends it back to the corner. */}
      <Tooltip content="drag to move · double-click to reset">
        <span
          role="button"
          aria-label="drag the voice bar — double-click to reset"
          onPointerDown={onGrab}
          onDoubleClick={() => setView({ voiceBarPos: null })}
          className="vori-tap-min flex cursor-grab touch-none items-center px-3xs text-fg-faint transition hover:text-fg active:cursor-grabbing"
        >
          <GripVertical size={ICON.inline} strokeWidth={1.5} />
        </span>
      </Tooltip>
      <Face activity={displayActivity} bold />
      {/* The word, not just the face. Away from Home a silence is ambiguous:
          thinking and waiting look identical from across the room, and the
          face alone does not settle it.
          The WORD only — no detail line. This is a floating pill sitting
          over the user's work, and a detail that comes and goes at whatever length
          the current tool happens to have makes the whole thing breathe in
          and out under the cursor. A fixed width is worth more here than the
          extra fact; Home has the room for the detail, this does not. */}
      <span
        className="font-mono text-label font-semibold uppercase"
        style={{
          color: stateColorVar(displayActivity),
          letterSpacing: '0.5px',
          // LISTENING is the longest word here at nine characters, and the
          // face is monospace — so reserve it in `ch`, exactly, rather than
          // guessing a rem value. A guess that comes up short lets the pill
          // grow on one state and drag the popover's width with it; this
          // cannot. Ten `ch` for a nine-character word: the spare character
          // covers the letter-spacing with room over, and being exactly
          // right here is worth less than being certainly enough.
          minWidth: '10ch',
        }}
      >
        {STATE_WORD[displayActivity] ?? displayActivity}
      </span>
      <Plinth activity={displayActivity} />
      <Tooltip content={chatOpen ? 'close the conversation' : 'talk without leaving this screen'}>
        <button
          aria-label={chatOpen ? 'close the conversation' : 'open the conversation'}
          onClick={() => setChatOpen((v) => !v)}
          className="vori-tap-min rounded-sm border border-line p-sm text-fg-muted transition hover:text-fg"
          style={chatOpen ? { color: 'var(--fg)', borderColor: 'var(--line)' } : undefined}
        >
          {chatOpen ? <X size={ICON.inline} strokeWidth={1.5} /> : <MessageSquare size={ICON.inline} strokeWidth={1.5} />}
        </button>
      </Tooltip>
      <MuteButtons />
      <ConnBadge />

      {chatOpen && (
        /* Anchored to the bar, not the viewport: the user can drag the bar
           anywhere and the panel comes with it. It opens upward by default
           and flips below when the bar is near the top, so it never runs off
           the screen. Absolute inside the bar's own fixed box — no second
           positioning system to keep in sync with the first. */
        <div
          className={`absolute right-0 flex flex-col overflow-hidden rounded-raised border border-line bg-overlay shadow-elev-overlay ${
            flipDown ? 'top-full mt-sm' : 'bottom-full mb-sm'
          }`}
          // exactly the bar's width, so it reads as the bar opening rather
          // than a separate window that happens to be nearby — but that
          // depends on measurement succeeding. maxWidth is the belt to
          // barWidth's braces: if a future bug leaves barWidth at 0 again,
          // the panel still cannot grow past a sane ceiling. Worst case is
          // a panel a bit wider than the bar, never one that keeps growing.
          style={{
            width: barWidth || undefined,
            maxWidth: 'min(24rem, calc(100vw - 32px))',
            height: 'min(28rem, 60vh)',
          }}
        >
          <div className={`flex shrink-0 items-center gap-sm px-md py-sm ${ROW_RULE.below}`}>
            <span className="font-mono text-label uppercase text-fg-faint">conversation</span>
            {/* The toggle on the bar already closes this, but the bar is
                BELOW the panel and nobody looks down to close a thing. Top
                right is where the hand goes; both work, and the duplicate
                costs one button. */}
            <CloseButton onClose={() => setChatOpen(false)} ariaLabel="close the conversation" className="ml-auto" />
          </div>
          <Conversation />
          <InputRow compact />
        </div>
      )}
    </div>
  );
}
