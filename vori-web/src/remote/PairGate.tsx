/**
 * The pairing gate (remote-web-ui R2): what a phone sees between opening
 * `/r/<token>` and the real app. A port of vori-server's
 * `packages/client/src/screens/index.ts` Connect / Loading / Disconnected
 * states and the connect state machine in its `main.ts`, in this app's own
 * type roles and nothing else — no new size, no new timing.
 *
 * Seven states, one truth (spec §8.2): `entry` is the brand moment — bare
 * `/r` with nothing on screen yet asking for anything, never skipped, and
 * the only screen with no `go()` guarding it because nothing is ever
 * routed back to it; `landing` is the camera, waiting for the Mac's QR
 * (remote PWA §4.1), opened only by a tap out of `entry` because that tap
 * is what makes the camera permission prompt arrive with context; `home`
 * is the passcode (a fresh scan always needs one; a stored credential
 * never reaches this screen, see below); `connecting` is the pair and the
 * WebRTC establishment with nothing yet to hold on screen — a first
 * connect, a cold open, or a manual rejoin off the disconnected screen,
 * but never a live session's drop; `connected` renders the
 * children — the app exactly as the desktop mounts it — over a
 * `Connection` bound to the data channel; `frozen` renders those same
 * children, still mounted, under `FrozenOverlay` while the peer is rebuilt
 * underneath them; `disconnected` is a deliberate interruption or a
 * session that is genuinely over, with two manual ways back — Reconnect,
 * which repeats the call that landed here, and Scan a new code, which
 * clears the credential outright and never depends on why Reconnect
 * failed. The server's bland refusal is shown verbatim; the client adds
 * nothing.
 *
 * Reconnection is a FREEZE, not a teardown (freeze-reconnect.md §3.1). A
 * drop of the LIVE peer connection holds the picture where it is — the
 * transcript, the open panels, an attached shell all stay mounted — and
 * reconnect.ts's ladder builds a fresh peer under it; each successful
 * attempt rebinds `Connection` to the new channel (design assumption 6),
 * and `useLive`'s conn — what the machine chip and the unreachable overlay
 * read — follows the ladder's own transitions. What a drop tears down is
 * the peer, and ONLY the peer: not the microphone (micHold.ts), not the
 * wake lock (rtc.ts:248-256), and no longer the app. The teardown was the
 * defect; the reconnection always worked.
 */

import { useEffect, useRef, useState, type ReactNode } from 'react';
import type { Activity } from 'vori-types';
import { isNativeIOSShell, notifyNativeHostRescanNeeded } from '../app/platform';
import { Button } from '../components/Button';
import { Face, Plinth } from '../components/Face';
import { connection } from '../connection/connection';
import { CrossFade } from '../app/motion';
import { chimeSessionEnded, dropChime, returnChime } from './chime';
import { useMuteSounds } from './muteSounds';
import { useLive } from '../store/live';
import { decideColdOpen } from './coldopen';
import { clearCredential, insideWindow, isSpentToken, pairForConnect, RATE_LIMITED, storedCredential, tokenFromUrl } from './connect';
import { FrozenOverlay } from './FrozenOverlay';
import { reloadForBundle } from './uiBundle';
import { SpeakerFaultBanner } from './SpeakerFaultBanner';
import * as micHold from './micHold';
import { establish, holdWakeLock, releaseWakeLock, type EstablishOutcome, type RtcSession } from './rtc';
import { createReconnectDriver, type LadderState } from './reconnect';
import { EntryScreen } from './scanner/EntryScreen';
import { LandingScreen } from './scanner/LandingScreen';
import { RemoteEndContext } from './endContext';
import { RtcDataChannelTransport } from './transport';
import { Wordmark } from '../components/Wordmark';
import { TextField } from '../components/Field';

type Screen = 'entry' | 'landing' | 'home' | 'connecting' | 'connected' | 'frozen' | 'disconnected';

/**
 * `disconnected` is an ICE state that can heal itself with no rebuild at
 * all (design §3.2) — closing the peer the instant it appears is us
 * finishing off a connection that might have lived. This is how long a
 * `disconnected` is given to become `connected` again before it is treated
 * as a drop; `failed` skips the wait entirely, because ICE only reports
 * that once it has already given up.
 *
 * A FIRST GUESS, not a measured one (coldopen.ts:19-26's own words) — the
 * client log records `peer_closed`/`peer_connected`, not the browser's own
 * `disconnected → connected` self-heals, so there is no dataset to size
 * this from yet.
 */
export const FREEZE_GRACE_MS = 2000;

/**
 * How long a replacement data channel has to open on a peer whose ICE is
 * still up before the close is treated as a real drop (state-sync T11).
 *
 * One DCEP round trip, not a handshake: there is no offer, no answer poll
 * and no gathering behind it. Eight seconds is generous for that and still
 * two seconds inside the Mac's own `REMOTE_CHANNEL_REOPEN_S`, so the phone
 * always gives up first and the Mac's timer is the backstop rather than a
 * second opinion.
 */
export const CHANNEL_REOPEN_MS = 8_000;

/** How long the entry screen's brand moment holds before a stored
 *  credential auto-advances into a rejoin, read off the one token this
 *  product already spends on a single expressive, once-per-session beat
 *  (index.css's `--dur-arrive`) rather than a duration invented for this.
 *  A tap on Connect skips the wait outright, so this only ever matters
 *  once someone sits still. */
function entryBeatMs(): number {
  const FALLBACK = 400;
  if (typeof document === 'undefined') return FALLBACK;
  const raw = getComputedStyle(document.documentElement).getPropertyValue('--dur-arrive').trim();
  const ms = raw.endsWith('ms') ? parseFloat(raw) : raw.endsWith('s') ? parseFloat(raw) * 1000 : NaN;
  return Number.isFinite(ms) ? ms : FALLBACK;
}

interface GateState {
  screen: Screen;
  /** connecting after a drop, not a first connect — a different promise */
  reconnecting: boolean;
  /** the server's refusal, or client-local guidance, on the home screen */
  notice: string | null;
  /**
   * Wall clock at the moment the picture was held, for the frozen overlay's
   * elapsed count. Set once per freeze and never refreshed while one runs —
   * committing a drop that has already been holding for two seconds must
   * not restart the count at zero, because the two seconds happened.
   */
  frozenAt?: number;
  /**
   * Did the session actually END, or is it merely not reachable from here?
   * The disconnected screen used to read that off `notice` being set, which
   * conflated the two the moment a second thing had something to say — and
   * the second thing (`held`) is precisely the case where the session has
   * NOT ended. Absent means no.
   */
  ended?: boolean;
}

const PASSCODE_LENGTH = 6;

/**
 * What the landing screen says when the gate got here from a failure
 * rather than from a first visit. One place, beside every other thing
 * this gate tells someone: a sentence for what happened, a sentence for
 * what to do about it, and never a word about the machinery.
 */
const NOTICE_CAMERA_DENIED =
  "Ginu can't use the camera. Turn camera access on for Ginu in your phone's settings, then open this again.";
/** The microphone, in three different facts. Each says what happened and
 *  what to do about it, for the two browsers a phone tester is likely in. */
const NOTICE_MIC: Record<micHold.MicFailure, string> = {
  refused:
    'Ginu needs the microphone and this browser has it blocked. ' +
    'iPhone Safari: tap aA in the address bar, then Website Settings, then Microphone, then Allow. ' +
    'Android Chrome: tap the icon left of the address, then Permissions, then Microphone, then Allow. ' +
    'Then tap Connect.',
  unavailable:
    "This page can't use a microphone here: the browser has none, or the page isn't secure, " +
    'or it is open inside another app. Open the link in Safari on iPhone or Chrome on Android, then try again.',
  busy:
    'Another app is using the microphone. End the call or close the recorder, then tap Connect.',
};
/** One plain line, before the browser's own prompt, so the prompt is not
 *  answered cold. */
const MIC_WHY = 'Ginu needs your microphone so you can talk to your computer. Your browser will ask next.';
const NOTICE_NO_CAMERA =
  "There's no camera here to scan with. Point your phone's own camera at the code on your computer instead.";
const NOTICE_GAVE_UP: Record<'ended' | 'unreachable', string> = {
  ended: "That session has ended. Scan the code on your computer's screen to start a new one.",
  unreachable: "Couldn't reach Ginu. Check this phone's connection, then scan the code on your computer.",
};

/** What a deliberate end says on the disconnected screen, so it never reads
 *  as the ladder having given up (§2.4: three different facts, and two of
 *  them used to look identical). `ended` on THIS screen means the session
 *  was ended on purpose; the ladder's own give-up paths leave it unset. */
const ENDED_BY_YOU = 'you ended this session — the mic is back on your computer';

/** And the fourth fact, and the reason `ended` had to become its own field:
 *  the rejoin was refused while this phone's window is still open. The
 *  session on the Mac is NOT over — it is held for the rest of the window —
 *  so this says so, keeps the credential, and offers the way back without
 *  sending anyone to the camera. */
const NOTICE_HELD =
  "Couldn't rejoin just now. The session on your computer is still open — try again.";

/** DEFINITE_REFUSAL_LIMIT straight refusals against the same credential —
 *  connect.ts has already cleared it by the time this is shown, regardless
 *  of what the window clock said, because a clock a restarted relay never
 *  touched cannot keep outvoting the same answer three times running. */
const NOTICE_RESET =
  'The connection to your computer was reset — scan the code on its screen.';

/** Always available off `disconnected`, whatever got someone there (task
 *  A): a terminal screen with exactly one action that repeats the failure
 *  that landed on it is a trap, and Reconnect is exactly that action when
 *  the credential is the thing that's dead. This clears it unconditionally
 *  and opens the camera — the one route this screen cannot fail to offer. */
const NOTICE_SCAN_AGAIN = "Scan the code on your computer's screen to reconnect.";

/** How long a deliberate end waits for the Mac's ack before closing the
 *  peer connection under it. The act travels down the data channel, and
 *  `pc.close()` aborts that association — closing first would leave the
 *  Mac to discover the end through its 25 s idle deadline instead of being
 *  told. A live channel acks in milliseconds; this is only the ceiling on
 *  how long the phone waits for one before letting go anyway. */
const END_ACK_GRACE_MS = 1500;

/**
 * The passcode, drawn as a proper one-time-code field: one cell per
 * digit, reading off the same string a plain input would hold. Entry
 * itself is still that one real input underneath — value, the digit
 * filter, the numeric pad, `autoComplete="one-time-code"` for the SMS
 * autofill sheet — stretched invisibly over the cells, so a tap anywhere
 * in the row focuses it and autofill lands exactly as it always did.
 * The cells only render what's already there; they never touch entry.
 */
function PasscodeBoxes({ value, onChange, length }: {
  value: string;
  onChange: (next: string) => void;
  length: number;
}) {
  const [focused, setFocused] = useState(false);
  return (
    <div className="relative w-full" style={{ height: 52 }}>
      <div
        aria-hidden
        className="pointer-events-none absolute inset-0 grid gap-sm"
        style={{ gridTemplateColumns: `repeat(${length}, minmax(0, 1fr))` }}
      >
        {Array.from({ length }, (_, i) => {
          const active = focused && i === value.length;
          return (
            <div
              key={i}
              className="flex items-center justify-center rounded-sm border font-mono text-heading text-fg transition-colors duration-micro"
              style={{
                background: 'var(--bg-sunken)',
                borderColor: active ? 'var(--border-focus)'
                  : i < value.length ? 'var(--line)' : 'var(--line)',
              }}
            >
              {value[i] ?? (active && (
                <span
                  style={{
                    width: 2, height: '1.1em', background: 'var(--border-focus)',
                    animation: 'vori-caret 1.1s step-end infinite',
                  }}
                />
              ))}
            </div>
          );
        })}
      </div>
      <TextField
        bare
        autoFocus
        value={value}
        onChange={(e) => onChange(e.target.value.replace(/\D/g, '').slice(0, length))}
        onFocus={() => setFocused(true)}
        onBlur={() => setFocused(false)}
        // a numeric pad without a number input — leading zeros are
        // legal passcodes, and a number field would eat them
        type="text"
        inputMode="numeric"
        autoComplete="one-time-code"
        maxLength={length}
        aria-label="passcode"
        className="absolute inset-0 h-full w-full cursor-text border-none text-center"
        style={{ color: 'transparent', caretColor: 'transparent', letterSpacing: '0.5em' }}
      />
    </div>
  );
}

/** The pair-and-establish pass, in the app's own "this is moving" cue
 *  (StatusPill's running dot) rather than an invented spinner — the
 *  house rule is no invented spinners, and the Plinth's own thinking
 *  drift beside it already carries the rest of the motion. */
function ConnectingNotice({ reconnecting }: { reconnecting: boolean }) {
  return (
    <div className="flex items-center gap-sm">
      <span aria-hidden className="vori-task-pulse h-1.5 w-1.5 rounded-pill" style={{ background: 'var(--thinking)' }} />
      <span className="font-mono text-body text-fg-muted">
        {reconnecting ? 'reconnecting…' : 'negotiating WebRTC…'}
      </span>
    </div>
  );
}

export function PairGate({ children }: { children: ReactNode }) {
  // A token in the URL is a fresh scan: it already carries its own
  // context (the Mac's QR), so it skips straight to the passcode rather
  // than repeating a brand moment for a link that was just followed. With
  // no token — a bare `/r` open, fresh install or reopened tab — the entry
  // screen always shows first, whether or not a credential is stored: the
  // brand moment is never skipped (see entryBeatMs and the effect below
  // for what a stored credential does next).
  const openedWithToken = tokenFromUrl(new URL(location.href)) !== null;
  const hasStoredCredential = storedCredential() !== null;
  // Who muted the user, kept current for the chimes, and the muted-speech nudge.
  useMuteSounds();
  const [state, setState] = useState<GateState>({
    screen: openedWithToken ? 'home' : 'entry',
    reconnecting: false,
    notice: null,
  });
  const [passcode, setPasscode] = useState('');
  const [manualScreen, setManualScreen] = useState<'home' | 'disconnected' | null>(null);
  /**
   * What the reconnect ladder is doing, for the frozen picture to say out
   * loud. Reported by the driver rather than inferred here,
   * because the ladder is the only thing that knows whether an attempt is
   * in the air or how long the wait has left.
   *
   * It is deliberately NOT part of `GateState`: `go()` is the screen funnel
   * and this changes on a clock — a second-by-second countdown routed
   * through the screen machinery would be a re-render of every screen
   * change's bookkeeping. It is read by the frozen overlay alone.
   */
  const [ladder, setLadder] = useState<LadderState | null>(null);
  const session = useRef<RtcSession | null>(null);
  const screen = useRef<Screen>(state.screen);
  screen.current = state.screen;
  // Set while a `disconnected` is waiting out FREEZE_GRACE_MS to see if it
  // heals on its own. Cleared the instant it does, or once the commit it
  // guards has run — so its presence alone answers "is a grace pending".
  const freezeGraceTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  /** A channel re-open in flight (T11), and its deadline. Non-null means
   *  "do not start another one and do not commit a drop yet". */
  const reopenTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  /** Which attempt's peer the gate is currently listening to — see
   *  `attemptSession`'s `gen`. */
  const peerGen = useRef(0);
  // A refusal comes out of attemptSession as one word, which loses what
  // the cold open needs: whether the server answered, and whether it was
  // ever asked. Kept beside the attempt rather than widened into the
  // reconnect driver's contract, which has no use for either.
  const lastRefusal = useRef<{ refusal: string; unreachable?: boolean; local?: boolean; exhausted?: boolean; rateLimited?: boolean } | null>(null);
  // Set the instant the user asks to end, cleared only by a fresh
  // user-initiated connect. The ladder must never run after a deliberate
  // end (§2.3: "a deliberate end that immediately reconnects itself is the
  // worst possible outcome"), and a flag read synchronously is a stronger
  // guarantee than the screen check below — that one depends on a re-render
  // having happened first.
  const ending = useRef(false);
  // Flipped on unmount only, and declared up here with the other lifetime
  // flags because two things read it: `runColdOpen`, so a loop mid-await (a
  // `setTimeout` backoff, a pending `attemptSession`) stops touching a gate
  // that is no longer there; and `liveSession`, so a peer or channel that
  // dies as the gate goes away is nobody's drop.
  const unmounted = useRef(false);
  // Set when a fresh channel has been bound UNDER a held picture, cleared
  // when the picture lets go. It is what tells the unfreeze effect below
  // that the `live` it is watching for belongs to a rebuilt peer rather
  // than to the session that is simply still running — a `disconnected`
  // blip freezes the screen while the state layer is perfectly live, and
  // without this that freeze would let go on the same frame it started.
  const awaitingLive = useRef(false);
  // a token in the URL means a fresh scan: the passcode is required; a
  // stored credential alone reconnects silently (spec §4.2)
  // A token this device already spent is not a fresh scan: the stored
  // credential takes over, and no passcode is wanted for it.
  const freshToken = openedWithToken && !(storedCredential() !== null && isSpentToken(tokenFromUrl(new URL(location.href))));
  const needsPasscode = freshToken || storedCredential() === null;

  // The wake lock belongs to the GATE, not to a session (rtc.ts's `close`
  // explains why): `connecting` needs the screen awake just as much as
  // `connected` does, because that is where the reconnect ladder runs and a
  // suspended page cannot finish it. `home` and `disconnected` are the only
  // two screens with nothing in flight, and this is the one funnel every
  // screen change goes through, so releasing here is complete by
  // construction rather than by remembering.
  const go = (next: GateState) => {
    if (next.screen === 'home' || next.screen === 'disconnected' || next.screen === 'landing') releaseWakeLock();
    // Kept current here as well as at render, so a caller mid-await reads
    // where the gate has been sent, not where the last paint left it.
    screen.current = next.screen;
    setState(next);
  };

  /**
   * Is there a LIVE session for an event to be a drop OF?
   * IT IS A PEER WE HOLD, NOT A SCREEN WE ARE ON — and that correction is
   * the long lockout. This used to read `connected`, or
   * `frozen` with a grace still pending, and treat every other frozen state
   * as "already committed, so this is a late echo of the peer we just
   * closed". That is true of an echo and false of the case it also caught:
   * a rebind that SUCCEEDED lands on a frozen screen with no grace pending
   * and stays there until the snapshot arrives (`awaitingLive`, D3 below).
   * A fresh peer dying in that window was therefore discarded as an echo —
   * so the ladder, which `establish()` had already reported success to,
   * never restarted, and the app sat frozen in the foreground until it was
   * force-quit.
   *
   * `session.current` is the peer this gate is holding right now. It is
   * nulled by `commitDrop` and by a failed attempt, which is exactly the
   * set of moments an event stops being ours — and it says nothing about
   * which screen we happen to be painting. The Mac learned this same lesson
   * on its own side of the wire (`session._wire_remote`: "still_wanted keys
   * on PEER IDENTITY, not lifecycle state").
   *
   * A deliberate end and an unmounted gate are nobody's drop at all.
   */
  const liveSession = () =>
    !ending.current
    && !unmounted.current
    && session.current !== null
    && (screen.current === 'connected' || screen.current === 'frozen');

  /** Hold the picture. Idempotent by screen, so a commit can call it
   *  without wondering whether the grace already did — and without
   *  restarting the elapsed count if it had. */
  const freeze = () => {
    if (screen.current === 'frozen') return;
    go({ screen: 'frozen', reconnecting: true, notice: null, frozenAt: Date.now() });
  };

  /**
   * Give this peer up and start building another one underneath the held
   * picture (§3.3). The order is deliberate and load-bearing: the picture
   * is held BEFORE `closePeer()`, so that every event our own teardown
   * produces — the peer's `failed`, the data channel's `onclose` — arrives
   * at a gate that already reads as committed and is ignored by
   * `liveSession()` above. Closing first would leave a window, however
   * short, in which our own close looked like a fresh drop and started a
   * second ladder beside the first.
   */
  const commitDrop = () => {
    if (freezeGraceTimer.current !== null) clearTimeout(freezeGraceTimer.current);
    freezeGraceTimer.current = null;
    // A re-open that was still hoping is over: this peer is being given up.
    if (reopenTimer.current !== null) clearTimeout(reopenTimer.current);
    reopenTimer.current = null;
    // The falling tone, here and nowhere else (§4.7, E3): at the commit, not
    // when the picture first held. A `disconnected` that heals inside the
    // grace was never a drop the user needed to know about, and a sound is the one
    // thing a held screen cannot take back. `chime.ts` rations these to one
    // pair a minute, so a storm says "this is flaky" once.
    dropChime();
    freeze();
    // LET GO OF THE POINTER FIRST, THEN TEAR DOWN. `closePeer()` closes the
    // data channel, `Connection` reports that close, and it arrives back
    // here through `onTransportClosed` — synchronously, on this very stack.
    // While `session.current` still pointed at the peer being closed, that
    // re-entry read as a fresh drop of a live session and called `commitDrop`
    // again, forever. (The old screen-based `liveSession()` blocked it by
    // accident: `frozen` with no grace pending happened to be false here.
    // An accident is not a guard, and the same accident is what discarded a
    // NEW peer's death — see `liveSession()`.)
    const dying = session.current;
    session.current = null;
    dying?.closePeer();
    useLive.getState().setConn('reconnecting');
    reconnect.current.begin();
  };

  /**
   * The data channel died — and, since state-sync T11, that is no longer
   * the same thing as the session dying.
   *
   * B3 made a channel close call `commitDrop()`: the drop chime, the held
   * picture, `closePeer()` — which takes ICE, the TURN allocation and both
   * audio tracks with it — and ~37 s of rebuilding. The close was usually
   * SELF-INFLICTED: `Connection.startPing` closed the channel after two
   * missed pongs, and the pongs were missing because a megabyte of state
   * was chunked into SCTP ahead of them. Every ping-signature close in the
   * remote log happened with ICE up and audio flowing one way.
   *
   * DCEP opens a replacement channel on an established association with
   * no SDP renegotiation, so when the peer connection is still `connected`
   * the answer is one round trip rather than a rebuild: new `vori` and
   * `vori-ctl` channels on the SAME pc, rebound, with the held versions
   * claimed. Only if that does not open inside CHANNEL_REOPEN_MS is this a
   * real drop, and then it takes exactly the path it always did.
   * Nothing freezes and nothing chimes on this path. The audio never
   * stopped, so telling the user it dropped would be a lie they can hear.
   */
  const onTransportClosed = () => {
    if (!liveSession()) return;
    if (tryChannelReopen()) return;
    commitDrop();
  };

  /**
   * Replace the channel on a live peer. False when this is not that case —
   * no peer, ICE already gone, or an attempt is already in flight — and
   * the caller commits the drop instead.
   */
  const tryChannelReopen = (): boolean => {
    const live = session.current;
    if (!live || reopenTimer.current !== null) return false;
    if (live.pc.connectionState !== 'connected') return false;
    const gen = peerGen.current;
    let transport: RtcDataChannelTransport;
    try {
      const channel = live.pc.createDataChannel('vori');
      channel.binaryType = 'arraybuffer';
      const ctl = live.pc.createDataChannel(
        'vori-ctl', { ordered: false, maxRetransmits: 0 });
      transport = new RtcDataChannelTransport(channel, ctl);
    } catch {
      // A pc that will not open a channel is a pc that is going; the
      // ladder is the honest answer.
      return false;
    }
    reopenTimer.current = setTimeout(() => {
      reopenTimer.current = null;
      if (gen !== peerGen.current || !liveSession()) return;
      // Checked at the deadline rather than cancelled on open: the
      // transport owns the channel's `onopen` and one readyState read
      // here answers the only question that matters.
      if (transport.readyState === WebSocket.OPEN) return;
      commitDrop();
    }, CHANNEL_REOPEN_MS);
    connection.bindTransport(transport, {
      fresh: false,
      onClosed: () => { if (gen === peerGen.current) onTransportClosed(); },
    });
    return true;
  };

  /**
   * One pair-and-establish pass. A pairing refusal lands where the caller
   * says, with the server's message; success binds the channel and shows
   * the app; plain
   * failure is the caller's to react to — the connect entry and the retry
   * ladder react differently.
   */
  const attemptSession = async (
    code: string,
    /**
     * Where a refusal leaves someone: the passcode form by default, or
     * nowhere — the cold open places its own screen, because it is
     * mid-ladder and mounting the scanner between two retries would ask
     * for the camera on the way past.
     */
    refusalScreen: Extract<Screen, 'home'> | null = 'home',
    /**
     * The ladder's signal for THIS attempt, or undefined for a
     * user-initiated one. Handed straight to `establish()`, which is where
     * it matters: an attempt the ladder has given up on must close its peer
     * NOW rather than live out its answer poll and its prove while a fresh
     * offer is being posted at the same Mac (storm, reconnect.ts's header).
     *
     * Nothing else in here takes it. `pairForConnect` is one POST whose
     * result is either a peer to build or a refusal to read, and an aborted
     * ladder ignores both — `establish()` refuses an already-fired signal
     * outright, so an abort that lands during the pair costs one request
     * and no peer at all.
     */
    signal?: AbortSignal,
  ): Promise<'ok' | 'refused' | 'failed'> => {
    lastRefusal.current = null;
    // One number per attempt, taken BEFORE the old peer is closed. The peer
    // built below reports its states through a closure that captured this;
    // anything arriving from an earlier generation is an echo of a peer we
    // have already given up and is dropped on the floor. `session.current`
    // alone cannot tell the two apart during the window between closing the
    // old peer and assigning the new one, and that window contains a
    // `closePeer()` that synchronously produces exactly these events.
    const gen = ++peerGen.current;
    const mine = () => gen === peerGen.current;
    // The microphone BEFORE the pair, so a refusal never spends the token and
    // the prompt arrives as the answer to the tap that asked for it.
    // `ensure()` returns the held track when there is one, so the ladder's
    // own call and this one cost a single device open between them.
    const micTrack = await micHold.ensure();
    if (micTrack === null) {
      // Never under a held picture: the ladder just tries again.
      if (screen.current !== 'frozen') {
        go({ screen: 'home', reconnecting: false, notice: NOTICE_MIC[micHold.failure() ?? 'unavailable'] });
      }
      return 'refused';
    }
    const outcome = await pairForConnect(code);
    if (!outcome.ok) {
      lastRefusal.current = outcome;
      if (refusalScreen) go({ screen: refusalScreen, reconnecting: false, notice: outcome.refusal });
      return 'refused';
    }
    // This page is not the bundle the relay serves this Mac: go and fetch
    // the right one. Nothing is placed on screen, the page is leaving; the
    // credential just stored lets the new bundle rejoin on its own.
    if (reloadForBundle(outcome.paired)) return 'failed';
    // Pointer first, teardown second, same as `commitDrop` and for the same
    // re-entrancy reason. And nulled for the whole length of the attempt (a
    // pair POST, an offer POST, an answer poll) rather than left pointing at
    // a corpse until the replacement lands: `liveSession()` reads this, and
    // in here there is no peer for anything to be a drop of. What goes
    // wrong is reported by this function's return value.
    const previous = session.current;
    session.current = null;
    previous?.closePeer();
    // The track is the gate's (micHold.ts), not this session's: a drop must
    // tear down the peer without touching it. `ensure()` re-acquires only if
    // the previous track ended (an iOS phone call taking it, say); the
    // ordinary case hands back the same live track every attempt.
    const rtc: EstablishOutcome = await establish(outcome.paired, micTrack, false, {
          onConnectionState: (connState) => {
            // Only a drop of the LIVE session is a drop; a failing attempt
            // mid-connect reports through attemptSession's return instead.
            if (!mine() || !liveSession()) return;
            // A healed `disconnected` inside the grace leaves no trace: the
            // pending commit is cancelled, the picture lets go, and nothing
            // above this callback ever finds out one was threatened.
            if (connState === 'connected' && freezeGraceTimer.current !== null) {
              clearTimeout(freezeGraceTimer.current);
              freezeGraceTimer.current = null;
              if (screen.current === 'frozen') {
                go({ screen: 'connected', reconnecting: false, notice: null });
              }
              return;
            }
            // `failed` is ICE reporting it already gave up — no grace to
            // wait out. `disconnected` might still heal, so it only starts
            // the clock; a second `disconnected` before it fires does not
            // restart it.
            if (connState === 'failed') {
              commitDrop();
            } else if (connState === 'disconnected' && freezeGraceTimer.current === null) {
              // The picture holds AT ONCE, silently — no rebuild, no
              // chime, nobody told (§3.2). A held screen that un-holds
              // after 300 ms costs nothing; a live-looking screen over a
              // dead channel costs the user a sentence.
              freeze();
              freezeGraceTimer.current = setTimeout(commitDrop, FREEZE_GRACE_MS);
            }
          },
        }, { signal });
    if (!rtc.ok) {
      session.current = null;
      // Nothing places a screen UNDER a held picture. Mid-ladder these two
      // used to send a frozen app to the passcode form — tearing down the
      // transcript, the panels and an attached shell over a microphone the
      // car radio had for ten seconds, which is the exact teardown this
      // whole design exists to stop. Frozen, the ladder simply tries again;
      // `micHold.ensure()` runs first every time, so a mic that comes back
      // is picked up on the next pass without anyone being asked anything.
      const held = screen.current === 'frozen';
      // The ladder ended this one (`abort()`, or a `stop()`), and the driver
      // has already thrown the answer away — it discards any outcome from an
      // attempt that is no longer its own. So there is nothing to report and
      // nothing to place: no screen moves, and `failed` here is only the
      // word this function has for "did not connect". A deliberate end, a
      // tap on Connect and a fresh ladder all read it the same way, and all
      // three are already on their own screen.
      if (rtc.reason === 'aborted') return 'failed';
      if (rtc.reason === 'refused') {
        if (held) {
          // The server can say no at the OFFER stage as well as at the pair
          // stage, and outside the window that is the same fact and has to
          // reach the ladder's one ending (B4). Recorded only while held:
          // on a user connect the refusal has been shown verbatim already,
          // and `connect()` reads this ref to answer a different question.
          lastRefusal.current = { refusal: rtc.refusal ?? 'This link is no longer valid.' };
        } else {
          go({ screen: 'home', reconnecting: false, notice: rtc.refusal ?? 'This link is no longer valid.' });
        }
        return 'refused';
      }
      return 'failed';
    }
    session.current = rtc.session;
    // Every data channel bound to `connection` goes through this one call,
    // whichever end opened it (state-sync T13, f53aa308): a channel must
    // behave identically either way, so there is exactly one place that
    // turns a channel pair into a bound transport.
    const bindLiveTransport = (channel: RTCDataChannel, ctl: RTCDataChannel | null): void => {
      connection.bindTransport(new RtcDataChannelTransport(channel, ctl), {
        // NOT `fresh: rebind` any more (state-sync T6). D1 threw the held
        // versions away on every rebind because "the gap a freeze crosses is
        // not diffable with any confidence" — and it was right, then: a
        // patch carried no statement about what it was computed from, so a
        // relay bookkeeping error across a gap would have been silently
        // tolerated. A patch now names its `from`, so a claim that turns out
        // to be wrong is DETECTED and repaired with one `sync` for one
        // slice. The 1.45 MB every reconnect used to pay for that
        // uncertainty was, by measurement, buying nothing: a same-boot
        // reconnect is behind by a median of zero `agents` versions.
        //
        // `resync()` — the menu's hard refresh — is now the only path that
        // claims nothing, which is what it was always for.
        fresh: false,
        // Generation-guarded like the connection-state callback above, and
        // for the same reason: the next attempt's `closePeer()` fires this
        // channel's `onclose`, and a teardown we performed ourselves must not
        // come back as a drop of the peer that replaced it.
        onClosed: () => { if (mine()) onTransportClosed(); },
      });
    };
    // The constraint this listener exists for (state-sync T13, f53aa308):
    // every channel today is opened by the phone — the Mac only ever closes
    // one and waits out T11's reopen (`tryChannelReopen` below), because
    // this page had no `ondatachannel` handler to receive one the Mac
    // opened itself. That gap is closed here so the invariant holds by
    // construction rather than by every future caller remembering it; the
    // Mac side (`MacPeer.reopen_bulk_channel`) still deliberately does not
    // exercise this path — see its own comment for why — but the option is
    // open now that a channel it opened would not be silently lost.
    // `vori-ctl` may arrive before or after `vori`, so a lone ctl channel is
    // held until the bulk one it pairs with shows up.
    let pendingCtl: RTCDataChannel | null = null;
    rtc.session.pc.ondatachannel = (event) => {
      if (!mine() || !liveSession()) return;
      const incoming = event.channel;
      if (incoming.label === 'vori-ctl') {
        pendingCtl = incoming;
        return;
      }
      if (incoming.label !== 'vori') return;
      incoming.binaryType = 'arraybuffer';
      const ctl = pendingCtl;
      pendingCtl = null;
      bindLiveTransport(incoming, ctl);
    };
    // A rebind under a held picture is a different act from a first connect
    // (§4.4, D1/D3). `fresh` throws away the slice versions held from before
    // the drop so the `have` claims nothing and the server answers with the
    // whole state: the gap a freeze crosses is not diffable with any
    // confidence, and a snapshot's correctness does not depend on the
    // relay's detach/attach bookkeeping having been exactly right across it.
    const rebind = screen.current === 'frozen';
    // the state protocol's handshake is Connection's own `have`, sent the
    // moment it holds the channel; the app renders as it syncs
    bindLiveTransport(rtc.session.channel, rtc.session.ctl);
    // And the picture does NOT let go here (D3). A channel that is open is
    // not a session that is back: the state on screen is still the state
    // from before the drop until the snapshot lands, and un-holding at
    // channel-open would show a live-looking app over it. `awaitingLive`
    // hands that decision to the effect below, which waits for `live`.
    awaitingLive.current = rebind;
    if (!rebind) go({ screen: 'connected', reconnecting: false, notice: null });
    return 'ok';
  };

  /**
   * The ladder, with nothing left in it that can end a session (§4.2, task
   * B2). What used to be here: an `onGaveUp` for the 120 s window and an
   * `onWaitForUser` for "the mic was taken or the page was backgrounded",
   * both of which put someone on the disconnected screen while the session
   * on the Mac was still perfectly alive. The second one read a
   * `micHeldAtDrop` flag captured before the peer was closed — a flag that
   * only ever existed because closing the peer used to stop our own mic
   * track. micHold.ts ended that, and the flag went with it.
   *
   * `disconnected` is now reachable from exactly three places: a deliberate
   * end, the cold open, and the window ending (task B4). Never from a clock.
   */
  const reconnect = useRef(
    createReconnectDriver({
      /**
       * The ladder is the only thing that can end an attempt it started, and
       * this is where it does: `signal` fires the moment this attempt stops
       * being the one that matters, and `establish()` closes its peer on it.
       * Without it an abandoned attempt lived out its own 30 s answer poll
       * and 20 s prove — a Mac-side peer held open across the whole of the
       * next attempt's handshake, which is the shape of the storm
       * (`reconnect.ts`'s header, and `establish`'s `signal`).
       */
      attempt: async (signal) => {
        // The microphone first, every single attempt (§4.2). If iOS took
        // the track for a phone call, or it ended under us some other way,
        // this is where it comes back — BEFORE the ~35 s of pair, offer and
        // answer poll rather than after it, because the mic is the thing
        // that must not be left with the car radio a moment longer than it
        // has to be. `ensure()` hands back the same live track when there
        // already is one, so an ordinary attempt pays nothing for this.
        await micHold.ensure();
        // `null`, never the passcode form: this runs under a held picture,
        // and a screen placed under one is the teardown coming back.
        const result = await attemptSession('', null, signal);
        if (result !== 'refused') return result;
        /**
         * The one bounded ending in a design with no timeout (§4.5, B4).
         * `refused` reaching the driver stops the ladder for good, so the
         * only refusal allowed through is the one that is genuinely the
         * session being over:
         *
         * - `unreachable` is never it. The server was not reached, so it
         *   said nothing about any session — that is a tunnel, and a tunnel
         *   is what the retrying is FOR. It never ends the ladder, whatever
         *   the window says.
         * - A definite refusal INSIDE the window is the server disagreeing
         *   with the Mac about a session the Mac is still holding
         *   (connect.ts:237-254 keeps the credential for exactly this).
         *   Keep trying.
         * - A definite refusal OUTSIDE the window is the window ruling
         *   arriving as a fact the server reported, not a clock we ran.
         * - `exhausted` (task B) ends it too, and this is the one ending
         *   that does NOT check `insideWindow()` — deliberately. It exists
         *   for exactly the case where the window is the thing lying: a
         *   relay restart leaves it reading hours left while every rejoin
         *   comes back refused, and connect.ts has already cleared the
         *   credential by the time this flag is set. Checking the window
         *   here too would leave the ladder retrying forever against a
         *   credential that no longer exists.
         *
         * A client-local refusal (no credential, or one that outlived its
         * device key) counts as definite: it is not `unreachable`, which is
         * the whole of the test. Inside the window it retries harmlessly —
         * it asks the network for nothing — and outside it ends like any
         * other definite no.
         */
        const refusal = lastRefusal.current;
        if (refusal?.exhausted || refusal?.rateLimited) return 'refused';
        const definite = refusal !== null && refusal.unreachable !== true;
        return definite && !insideWindow() ? 'refused' : 'failed';
      },
      /**
       * What the ladder is doing, for the frozen picture to say (the
       * `icestorm` task's third item: "the user is told the connection is
       * being retried rather than watching nothing happen"). The elapsed
       * counter above it has always been honest and has never been enough — it
       * says time is passing, not that anything is being tried with it, and a
       * storm of identical attempts looked exactly like one slow one.
       *
       * Reporting only; the driver decides. `setLadder` is a React setter and
       * therefore stable, which is what makes it safe to capture in a ref
       * initialiser that runs once, on the first render.
       */
      onState: (next) => setLadder(next),
      /**
       * Reached only through the line above, which means: the window is
       * gone and the server said no. The session is over as a fact, so the
       * mic goes back — holding a device open for a session that has ended
       * is the desktop harm §4.3 names, with nothing left to weigh against
       * it — and the screen says ended rather than dropped.
       */
      onRefused: () => {
        micHold.release();
        // Same clearing as a deliberate end, for the same reason: this
        // session is over, and its unreturned drop must not come back as a
        // rising tone inside the next one.
        chimeSessionEnded();
        useLive.getState().setConn('unreachable');
        // `attempt()` above is the only thing that can have produced this
        // 'refused', and it just ran — nothing else touches `lastRefusal`
        // in between, so this read is the same refusal the driver is
        // reacting to. `exhausted` means connect.ts already cleared the
        // credential outright (task B): the camera, not another dead end.
        if (lastRefusal.current?.exhausted) {
          go({ screen: 'landing', reconnecting: false, notice: NOTICE_RESET });
          return;
        }
        if (lastRefusal.current?.rateLimited) {
          // Not an ending: the relay asked us to wait. Credential kept.
          go({ screen: 'disconnected', reconnecting: false, notice: RATE_LIMITED });
          return;
        }
        go({
          screen: 'disconnected',
          reconnecting: false,
          notice: NOTICE_GAVE_UP.ended,
          ended: true,
        });
      },
    }),
  );

  /**
   * The disconnect button's whole sequence (§2.3), and the order is the
   * design's:
   *
   * 1. STOP THE LADDER first, before anything can be noticed as a drop.
   * 2. Tell the Mac, down the channel that is still open. The act runs the
   *    same teardown `/remote off` does, which ends with `come_home` — so
   *    the mic and speaker are back at the desk about a second after the
   *    tap, rather than 25 s later when the idle deadline notices.
   * 3. Show the deliberate notice at once — the tap must not feel like it
   *    did nothing while the ack is in flight.
   * 4. Close the peer on the ack, or on the grace timeout if none comes.
   *    `go()` has already released the wake lock by then; this screen has
   *    nothing left in flight to keep the phone awake for.
   */
  const endSession = (): Promise<void> => {
    if (ending.current) return Promise.resolve();
    ending.current = true;
    reconnect.current.stop();
    // Neither chime, ever: the user knows, they did it. This only clears any pair
    // left outstanding — a drop that chimed and never returned — so the next
    // session can never open with a rising tone belonging to the last one.
    chimeSessionEnded();
    let closed = false;
    let settled!: () => void;
    const closedPromise = new Promise<void>((r) => { settled = r; });
    const closePeer = () => {
      if (closed) return;
      closed = true;
      settled();
      session.current?.closePeer();
      session.current = null;
      micHold.release(); // a deliberate end lets go of the mic too
    };
    try {
      connection.act('remote_disconnect', {}, () => closePeer());
    } catch {
      closePeer();          // no channel to tell anyone down; just let go
    }
    setTimeout(closePeer, END_ACK_GRACE_MS);
    // The other half of the ownership rule: a window ends when
    // it expires or when USER ends it, and this is the user ending it. Letting
    // go of the credential here is what makes that stick — without it the
    // next load of this page would find a credential, run the cold-open
    // rejoin by itself, and quietly reopen a session the user had just closed.
    clearCredential();
    useLive.getState().setConn('unreachable');
    go({ screen: 'disconnected', reconnecting: false, notice: ENDED_BY_YOU, ended: true });
    return closedPromise;
  };

  const connect = async (code: string, reconnecting: boolean) => {
    ending.current = false;
    // `abort()`, not `stop()` — and this is deliverable 2's other arm. A tap
    // on Connect can land on a ladder mid-attempt (the frozen screen's own
    // reconnect, or a cold open still looping), and `stop()` only ends that
    // attempt's SIGNAL: it then resolves a moment later, after we have
    // already posted a fresh offer at the same Mac. Two offers in the air is
    // exactly what the Mac's `_adopt_offer` supersedes on — so the attempt we
    // give up is allowed to finish letting go FIRST. `abort()` is `stop()`
    // plus that wait; it is bounded by `establish()` closing its peer, not
    // by anything we are waiting on from the network.
    await reconnect.current.abort();
    useLive.getState().setConn('connecting');
    go({ screen: 'connecting', reconnecting, notice: null });
    const result = await attemptSession(code);
    // A user-initiated attempt that failed without a refusal lands on the
    // disconnected screen; the ladder is only for drops of a live session.
    if (result === 'failed') {
      useLive.getState().setConn('unreachable');
      go({ screen: 'disconnected', reconnecting: false, notice: null });
      return;
    }
    // And a refusal inside the window says what the cold open says, rather
    // than what `attemptSession` just put on screen. The server's own words
    // are "This link is no longer valid" — verbatim, correctly, because
    // that is all the server knows — and while the Mac is holding the
    // window they are not true. The tap that got here was someone trying to
    // get back into a live session; telling them their link is dead is how
    // they stop trying.
    const refusal = lastRefusal.current;
    if (result === 'refused' && refusal?.exhausted) {
      // Task B: DEFINITE_REFUSAL_LIMIT straight refusals overrides the
      // window outright. connect.ts has already cleared the credential;
      // this only has to send someone to the camera instead of back to
      // the passcode form `attemptSession` just placed them on.
      useLive.getState().setConn('unreachable');
      go({ screen: 'landing', reconnecting: false, notice: NOTICE_RESET });
    } else if (result === 'refused' && refusal && !refusal.local && !refusal.unreachable
        && !refusal.rateLimited && insideWindow()) {
      useLive.getState().setConn('unreachable');
      go({ screen: 'disconnected', reconnecting: false, notice: NOTICE_HELD });
    }
  };

  const connectManually = async (code: string, reconnecting: boolean) => {
    if (manualScreen) return;
    setManualScreen(reconnecting ? 'disconnected' : 'home');
    try { await connect(code, reconnecting); }
    finally { setManualScreen(null); }
  };

  useEffect(() => {
    // Reset on every (re)mount, not just declared once: React.StrictMode's
    // dev-only mount → cleanup → mount rehearsal would otherwise flip this
    // true during the rehearsal's cleanup and leave it there forever, so
    // `runColdOpen` below would see itself as already unmounted before it
    // ever took its first turn through the loop.
    unmounted.current = false;
    // Taken and written to the client log here, once, so that "why did this
    // Mac tab keep the mic for an hour" (or "why did my phone give it up")
    // is answerable from a log rather than by guessing at a browser's
    // pointer media queries after the fact (§4.3).
    micHold.releasesOnLongFreeze();
    const driver = reconnect.current;
    return () => {
      unmounted.current = true;
      driver.stop();
      if (freezeGraceTimer.current !== null) clearTimeout(freezeGraceTimer.current);
      session.current?.closePeer();
      micHold.release();
      releaseWakeLock();
    };
  }, []);

  /**
   * Reopening the app (remote PWA §4.1): a phone that has paired before
   * tries to rejoin by itself, from the entry screen's auto-advance beat
   * (or immediately, if Connect was tapped before the beat elapsed —
   * `beginColdOpen` below guards against both ever running this twice).
   * Without this the same phone would reach a screen holding a single
   * Connect button and wait to be told to do the only thing it can do.
   *
   * The policy — retry silence, never retry an answer, and how long to
   * keep at it — is coldopen.ts's, so it can be read in a test; this is
   * only the loop that carries it out and the words it ends on.
   *
   * Either way the fall-back is the landing screen, not the disconnected
   * one: a cold open that failed never had a session to drop.
   */
  const runColdOpen = async () => {
    for (let attempt = 0; !unmounted.current; attempt++) {
      useLive.getState().setConn('connecting');
      go({ screen: 'connecting', reconnecting: false, notice: null });
      const result = await attemptSession('', null);
      if (unmounted.current || result === 'ok') return;
      // A mic refusal placed its own screen and its own way back; only
      // a pairing refusal leaves the gate on `connecting` for this loop
      // to answer for.
      if (screen.current !== 'connecting') return;
      const failure = lastRefusal.current;
      if (failure?.local) {
        // Nothing was asked and nothing can be: the credential outlived
        // its device key. That says nothing about the session, so it
        // gets the refusal's own words rather than an ending invented
        // for it.
        go({ screen: 'landing', reconnecting: false, notice: failure.refusal });
        return;
      }
      if (failure?.rateLimited) {
        // A definite back-off ends the loop; retrying inside it is how the
        // relay's limit gets hit harder. One tap on Reconnect, later.
        useLive.getState().setConn('unreachable');
        go({ screen: 'disconnected', reconnecting: false, notice: RATE_LIMITED });
        return;
      }
      if (failure?.exhausted) {
        // Task B, off the cold-open path this bug was actually observed
        // on: DEFINITE_REFUSAL_LIMIT identical refusals in a row, the
        // window notwithstanding. connect.ts already cleared the
        // credential; land on the camera instead of `held`'s single
        // Reconnect button, which would just be the fourth identical tap.
        useLive.getState().setConn('unreachable');
        go({ screen: 'landing', reconnecting: false, notice: NOTICE_RESET });
        return;
      }
      const next = decideColdOpen({
        result,
        answered: failure?.unreachable !== true,
        attempt,
        // Read fresh each pass, not captured at mount: a loop that has
        // been retrying for hours must notice the moment the window it is
        // waiting on actually runs out.
        insideWindow: insideWindow(),
      });
      if (next.action === 'give_up') {
        useLive.getState().setConn('unreachable');
        if (next.reason === 'held') {
          // The session is still open on the Mac; this phone just could
          // not get back into it this time. `disconnected`, not
          // `landing`: the scanner asks for the camera and asks someone
          // to look at the Mac, and neither is what a phone with a live
          // window and a good credential needs. One tap tries again.
          go({ screen: 'disconnected', reconnecting: false, notice: NOTICE_HELD });
          return;
        }
        go({ screen: 'landing', reconnecting: false, notice: NOTICE_GAVE_UP[next.reason] });
        return;
      }
      await new Promise((r) => setTimeout(r, next.delayMs));
    }
  };

  // The one door into the cold-open loop — idempotent, because the entry
  // screen's timer and its Connect button both call it, and a tap that
  // beats the timer must not also have the timer fire the loop a second
  // time a moment later.
  const coldOpenStarted = useRef(false);
  const beginColdOpen = () => {
    if (coldOpenStarted.current) return;
    coldOpenStarted.current = true;
    void runColdOpen();
  };

  /**
   * The unfreeze (§4.6, D3): the picture un-holds when the fresh state has
   * LANDED, not when the channel opened. `syncing` is a live transport over
   * a screen still showing what it showed before the drop; `live` is the
   * snapshot having arrived and the app being true again.
   *
   * A channel that opens and never syncs therefore leaves the app frozen —
   * which is correct, and is the case that would otherwise put a
   * live-looking screen over an unsynced state. If that channel then dies,
   * `onTransportClosed` starts the ladder again underneath.
   */
  const conn = useLive((s) => s.conn);
  useEffect(() => {
    if (state.screen !== 'frozen' || !awaitingLive.current || conn !== 'live') return;
    awaitingLive.current = false;
    go({ screen: 'connected', reconnecting: false, notice: null });
    // The rising tone, at the same moment the picture lets go — never at
    // channel-open, which is a promise the screen cannot keep yet. It sounds
    // only if its own falling tone did (chime.ts's `returnOwed`), so a
    // rationed drop is a silent return and the pair stays atomic.
    returnChime();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- go/state are the render's own
  }, [state.screen, conn]);

  // The auto-advance: only a stored credential ever gets one — a fresh
  // pair has nothing to rejoin with and waits for the tap outright. Skipped
  // entirely once `beginColdOpen` has already run (the tap raced the beat).
  useEffect(() => {
    if (openedWithToken || !hasStoredCredential) return;
    const t = setTimeout(beginColdOpen, entryBeatMs());
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- boot-time, once
  }, []);

  // The native-host handoff: `landing` is this page's OWN
  // camera scanner, and a native shell must never be left showing it — see
  // `notifyNativeHostRescanNeeded`'s own note for why. Fired once per
  // arrival at the screen (the dependency array), not on every render of
  // it; the native side reacts by tearing this page down and mounting its
  // own pairing screen, so there is nothing further for this effect to do
  // once it has posted.
  useEffect(() => {
    if (state.screen === 'landing') notifyNativeHostRescanNeeded();
  }, [state.screen]);

  // The brand moment: always shown first for a visit with no
  // token, so opening the link never drops straight into a camera or a
  // silent reconnect with no context. A tap either opens the scanner (no
  // credential — there is nothing else this phone can do) or skips
  // straight to `beginColdOpen`, which the auto-advance effect above would
  // otherwise have started on its own after the beat.
  if (state.screen === 'entry') {
    return (
      <EntryScreen
        onConnect={() => {
          if (hasStoredCredential) beginColdOpen();
          else go({ screen: 'landing', reconnecting: false, notice: null });
        }}
      />
    );
  }

  // The end routine is published to the app rather than rendered beside
  // it: the button belongs in the top bar, in the RemoteChip's slot
  // (RemoteSessionControls.tsx explains why), and the bar is inside the
  // app. The provider wraps nothing else, so the button exists exactly
  // while a remote session does — and the app's layout is untouched.
  //
  // `frozen` renders the SAME children, and that one `||` is the whole
  // point of freeze-reconnect.md: React must never unmount this subtree
  // for a dropped peer. Everything mounted inside it — an attached shell's
  // pty, the scroll positions, the open panels — is thrown away by an
  // unmount and cannot be got back by reconnecting, so the reconnect
  // ladder runs underneath a held picture rather than in place of one.
  // The overlay is mounted either way, so it has an exit fade to run when
  // the freeze lets go rather than vanishing on the frame the peer
  // returns (usePresence, the UnreachableOverlay pattern).
  if (state.screen === 'connected' || state.screen === 'frozen') {
    const frozen = state.screen === 'frozen';
    return (
      <RemoteEndContext.Provider value={endSession}>
        {/* A frozen picture, not a browsable one (§4.6, C4). `inert` takes
            taps, focus, text entry and the keyboard away from the whole
            subtree; `pointer-events: none` is the half of it that older
            engines honour, and it is written inline rather than as a class
            so it is legible to anything asking the computed style. A tap
            under here would at best queue an act against a session that
            cannot hear it — the exact lie the freeze exists to prevent.

            The wrapper is ALWAYS rendered and always `display: contents`:
            it generates no box, so the app's `h-full` still resolves
            against `#root` and the layout is untouched — and adding or
            removing an element around `children` would remount the whole
            app, which is the one thing this design must never do. */}
        <div
          style={{ display: 'contents', pointerEvents: frozen ? 'none' : undefined }}
          {...(frozen ? ({ inert: '' } as Record<string, string>) : {})}
        >
          {children}
        </div>
        <FrozenOverlay
          frozen={frozen}
          since={state.frozenAt}
          ladder={ladder}
          // Straight through to the driver, with no state of its own in
          // between: the ladder is the only thing that knows whether there
          // is a rung to bring forward, and it already refuses the tap when
          // there is not. A gate-side guard here would be a second opinion
          // about a fact it does not own.
          onRetryNow={() => reconnect.current.retryNow()}
          onEnd={endSession}
        />
        <SpeakerFaultBanner />
      </RemoteEndContext.Provider>
    );
  }

  // One instrument, four moods: the face and plinth read the same
  // activity vocabulary the rest of the app uses, so this never sits
  // still — muted while there's nothing to connect to, thinking while a
  // connection is being made, and on the way out either the flat red of
  // a deliberate end or the held accent of a drop that still wants back
  // in. The words below say which; the face says it too.
  const activity: Activity =
    state.screen === 'connecting' ? 'thinking'
    : state.screen === 'disconnected' ? (state.ended ? 'muted' : 'paused')
    : 'muted';
  const shownScreen = state.screen === 'connecting' && manualScreen ? manualScreen : state.screen;

  return (
    <div
      className="flex h-full flex-col items-center justify-center gap-2xl bg-bg px-2xl text-fg"
      style={{ paddingTop: 'env(safe-area-inset-top)', paddingBottom: 'env(safe-area-inset-bottom)' }}
    >
      <div className="flex flex-col items-center gap-sm">
        <Face activity={activity} role="title" />
        <Plinth activity={activity} />
        <Wordmark className="text-fg-faint" height="1.4em" />
      </div>

      {/* One piece, not four screens: the state-specific content swaps
          in place (rule 10, --dur-swap) under the one instrument above,
          which never remounts between them. */}
      <CrossFade id={shownScreen} className="w-full max-w-xs" fadeIn={false}>
        {/* Inside a native shell this screen is a hold: the effect above has
            already told the host to take over, and rendering the scanner
            here would be the exact black box this page must never show
            (see `notifyNativeHostRescanNeeded`). The instrument above still
            reads as "waiting" while the host swaps this page out. */}
        {state.screen === 'landing' && !isNativeIOSShell() && (
          <LandingScreen
            notice={state.notice}
            onFault={(fault) =>
              go({
                screen: 'landing',
                reconnecting: false,
                notice: fault === 'denied' ? NOTICE_CAMERA_DENIED : NOTICE_NO_CAMERA,
              })
            }
          />
        )}

        {shownScreen === 'home' && (
          <form
            className="flex w-full flex-col items-center gap-lg"
            onSubmit={(e) => { e.preventDefault(); holdWakeLock(); void connectManually(passcode, false); }}
          >
            <p className="text-center text-body text-fg-muted">
              {needsPasscode ? 'Enter the passcode from your computer.' : 'Reconnect with this phone’s saved pairing.'}
            </p>
            <p className="text-center text-label text-fg-faint">{MIC_WHY}</p>
            {needsPasscode && (
              <PasscodeBoxes value={passcode} onChange={setPasscode} length={PASSCODE_LENGTH} />
            )}
            <Button
              type="submit"
              pending={manualScreen !== null}
              variant="primary"
              disabled={needsPasscode && passcode.length < PASSCODE_LENGTH}
              className="w-full"
              style={{ paddingTop: '0.75rem', paddingBottom: '0.75rem' }}
            >
              Connect
            </Button>
            {/* Unconditional, same reasoning as the `disconnected` screen's
                own escape (task A): this form is only ever reached with a
                stored credential that just failed once, or a token whose
                passcode nobody has to hand — either way, repeating the same
                Connect is not the only thing anyone here can do. */}
            <Button
              type="button"
              variant="secondary"
              disabled={manualScreen !== null}
              onClick={() => {
                clearCredential();
                go({ screen: 'landing', reconnecting: false, notice: NOTICE_SCAN_AGAIN });
              }}
              className="w-full"
              style={{ paddingTop: '0.75rem', paddingBottom: '0.75rem' }}
            >
              Scan a new code
            </Button>
            {state.notice && (
              <span role="alert" className="text-center text-body" style={{ color: 'var(--error)' }}>
                {state.notice}
              </span>
            )}
          </form>
        )}

        {shownScreen === 'connecting' && (
          <div className="flex flex-col items-center">
            <ConnectingNotice reconnecting={state.reconnecting} />
          </div>
        )}

        {shownScreen === 'disconnected' && (
          // Two different facts, and until now they landed on the same
          // wording (§2.4): the ladder exhausting itself is a failure the
          // phone is apologising for, and a deliberate end is not. The
          // way back is the same button either way — the face above
          // tells the two apart now, so the words don't have to carry
          // the whole difference alone.
          <div className="flex w-full flex-col items-center gap-lg">
            <div className="flex flex-col items-center gap-xs">
              <span className="text-heading text-fg">
                {state.ended ? 'Session ended' : 'Session dropped'}
              </span>
              <span className="font-mono text-body text-fg-faint">
                {state.notice ?? 'audio paused'}
              </span>
            </div>
            <Button
              variant="primary"
              pending={manualScreen !== null}
              onClick={() => { holdWakeLock(); return connectManually('', true); }}
              className="w-full"
              style={{ paddingTop: '0.75rem', paddingBottom: '0.75rem' }}
            >
              Reconnect
            </Button>
            {/* Task A: present on EVERY route into this screen, not
                conditional on `ended`/`notice`/`insideWindow()`. Reconnect
                is right far more often than not — it repeats the one call
                that already failed, and the ordinary case behind that is
                transient — so it stays primary; this is the way out when
                the credential itself is the thing that's dead and no
                number of taps on Reconnect will ever change that. */}
            <Button
              variant="secondary"
              disabled={manualScreen !== null}
              onClick={() => {
                clearCredential();
                go({ screen: 'landing', reconnecting: false, notice: NOTICE_SCAN_AGAIN });
              }}
              className="w-full"
              style={{ paddingTop: '0.75rem', paddingBottom: '0.75rem' }}
            >
              Scan a new code
            </Button>
          </div>
        )}
      </CrossFade>
    </div>
  );
}
