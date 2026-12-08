/**
 * The held picture (freeze-reconnect.md §4.6).
 *
 * What this replaces: a dropped remote connection used to unmount the entire
 * app and put a reconnect screen where it had been. The app is now still
 * there underneath — the transcript, the panels, an attached shell, exactly
 * where they were — and this holds it while the peer is rebuilt. Like a
 * video call losing signal: the call is not ended, the picture holds.
 *
 * Three things it has to say, and nothing else:
 *
 * 1. **That it is held**, which the scrim and the `reconnecting` face do
 *    without a word — `·‿·`, eyes open but gone small, no blink, a flat
 *    plinth. Not the thinking drift: drift says work is happening, and none
 *    is.
 * 2. **What the microphone is doing.** The whole defect was a phone in a
 *    car handing the mic to the car radio for the two seconds of a rebuild;
 *    micHold.ts is what fixed it, and this is where someone can read that it
 *    is fixed. On a desktop tab, and only there, the line changes after
 *    ninety seconds to say the mic was given back, with one tap to take it
 *    again (§4.3 — nothing on macOS ever reclaims it, so holding forever
 *    means a lit recording indicator over a session that may never return).
 * 3. **How long it has been held.** The ladder never times out (§4.5), so
 *    "it has been four minutes" is the only honest signal there is — without
 *    a number that moves, indefinite retry is indistinguishable from hung.
 *    This is the one thing on a frozen screen that is allowed to move.
 *
 * Motion is `usePresence` + `phaseClass('fade', …)`, the same presence
 * `UnreachableOverlay` uses (VoiceBar.tsx:143-155) and for the same reason —
 * a full-bleed takeover has no edge to move, so it is opacity only. It
 * therefore inherits `--dur-enter` / `--dur-exit` and the reduced-motion
 * block, and introduces no timing of its own (CLAUDE.md).
 */

import { useEffect, useState } from 'react';
import { Button } from '../components/Button';
import { DisconnectConfirm } from '../components/DisconnectConfirm';
import { Face, Plinth, STATE_WORD, stateColorVar } from '../components/Face';
import { phaseClass, usePresence } from '../app/motion';
import * as micHold from './micHold';
import type { LadderState } from './reconnect';

/** m:ss, and h:mm:ss once it has run that long. Not VoiceBar's `heldFor`,
 *  which goes to whole minutes after the first one: that is right for a
 *  pause someone chose and wrong here, where a number that stops moving
 *  reads as the thing having hung. Seconds always tick. */
function elapsedText(totalSeconds: number): string {
  const s = Math.max(0, totalSeconds);
  const mm = Math.floor(s / 60) % 60;
  const ss = String(s % 60).padStart(2, '0');
  const h = Math.floor(s / 3600);
  return h > 0 ? `${h}:${String(mm).padStart(2, '0')}:${ss}` : `${mm}:${ss}`;
}

/**
 * What the ladder is doing, in the words the overlay says it in.
 * WHY THIS LINE EXISTS. The elapsed counter above it was written to answer
 * "indefinite retry is indistinguishable from hung" (`reconnect`'s third
 * thing) and it does — but it is the same number whether three attempts
 * have failed or none has been made, and ten attempts failed
 * in a row behind it. The phone showed `4:12` for four minutes and the
 * person holding it had no way to tell a working retry from a wedged one.
 * So the ladder now says which attempt it is on, and — while it is waiting
 * rather than working — how long the wait has left.
 *
 * `attempt` is the count of attempts already FAILED, so the number a person
 * would say out loud is always one more than it. The first attempt reads
 * "attempt 1", and so does the first rung of the backoff after it.
 *
 * Null means there is nothing honest to say (no ladder running, or one
 * parked while the page is hidden); the line is then not drawn at all rather
 * than drawn empty.
 */
export function retryText(ladder: LadderState | null, now: number): string | null {
  if (ladder === null) return null;
  const n = ladder.attempt + 1;
  if (ladder.inFlight) return `attempt ${n} — trying now`;
  if (ladder.retryAt === null) return null;
  // `ceil`, so the last second of a wait reads "in 1s" rather than "in 0s"
  // while it is still waiting.
  const left = Math.max(0, Math.ceil((ladder.retryAt - now) / 1000));
  return `attempt ${n} in ${left}s`;
}

/**
 * Whether there is a wait worth collapsing.
 * The "try now" button is offered only while the ladder is WAITING. In
 * flight there is nothing to bring forward — the attempt the user wants is
 * already running, `retryNow()` is a no-op against it, and a button that
 * did nothing on a screen where everything else is inert is the exact
 * impression this overlay exists to prevent. Null ladder, or one parked
 * with no rung pending, likewise: nothing scheduled, nothing to hurry.
 *
 * It does mean the button blinks through the first two rungs, which are a
 * second and two seconds long. That is accepted rather than smoothed over
 * with a threshold: the cost is three seconds of a freeze nobody is
 * reaching for a button in, and the alternative is a number invented to
 * make the UI calmer than the truth.
 */
export function canRetryNow(ladder: LadderState | null): boolean {
  if (ladder === null || ladder.inFlight) return false;
  return ladder.retryAt !== null;
}

export function FrozenOverlay({ frozen, since, ladder, onRetryNow, onEnd }: {
  /** the gate's `screen === 'frozen'` — held while true, fades out when it
   *  goes false, and stays mounted for the length of that fade */
  frozen: boolean;
  /** wall clock at the moment the picture was held, for the elapsed count */
  since?: number;
  /** what the reconnect ladder is doing, or null when none is running */
  ladder?: LadderState | null;
  /** the ladder's `retryNow` — collapses the wait the user is watching count
   *  down. The second control that stays live under a held picture, and
   *  the reason it earns that: the ladder can wait up to thirty seconds
   *  between attempts, and the browser only learns the network is back on
   *  platforms that implement the events for it. On a phone, the user knows
   *  first. */
  onRetryNow?: () => void;
  /** the gate's end routine. The one control that stays live while the app
   *  underneath is inert: rule 4 says a session ends when the user ends it, so
   *  the way to end it can never be behind a connection that is down. */
  onEnd?: () => unknown;
}) {
  const presence = usePresence(frozen, true);
  const [elapsed, setElapsed] = useState(0);
  /** `Date.now()` as of the last tick, so the countdown below is computed
   *  during a render rather than on a timer of its own. One clock for the
   *  whole overlay: two intervals a second apart would drift into showing a
   *  countdown that disagrees with the elapsed count beside it. */
  const [now, setNow] = useState(() => Date.now());
  /** desktop only, and only after DESKTOP_MIC_HOLD_MS — see the effect */
  const [confirmingEnd, setConfirmingEnd] = useState(false);
  const [micReleased, setMicReleased] = useState(false);
  const [reacquireFailed, setReacquireFailed] = useState(false);

  // Ticks once a second while frozen, and stops on unfreeze rather than on
  // unmount: the overlay outlives the freeze by the length of its own exit
  // fade, and a counter still climbing over a connection that came back is
  // the same lie in miniature that this component exists to prevent. The
  // last value simply stands for those few hundred milliseconds.
  useEffect(() => {
    if (!frozen || since === undefined) return;
    const read = () => {
      setElapsed(Math.floor((Date.now() - since) / 1000));
      // The same tick moves the countdown. The ladder reports its own
      // `retryAt` only when the wait starts or the state changes, which is
      // not often enough to draw a number that counts down.
      setNow(Date.now());
    };
    read();
    const t = setInterval(read, 1000);
    return () => clearInterval(t);
  }, [frozen, since]);

  /**
   * The desktop mic hold (§4.3, F1). A phone never runs this: the OS takes
   * the microphone back the moment another app wants it, so holding costs
   * nothing and losing it costs a sentence. A desktop tab is the opposite —
   * macOS lets processes share an input device, so nothing will ever reclaim
   * it and "hold forever" means a lit recording indicator for hours over a
   * session that may never come back. `releasesOnLongFreeze()` fails toward
   * holding, so anything ambiguous never reaches this timer at all.
   *
   * The wait is measured from when the picture was held, not from when this
   * effect ran, so it is ninety seconds of freeze either way. The ladder is
   * untouched: the next attempt calls `ensure()` like every other, and the
   * mic simply comes back with the session.
   */
  useEffect(() => {
    if (!frozen) {
      setMicReleased(false);
      setReacquireFailed(false);
      return;
    }
    if (!micHold.releasesOnLongFreeze()) return;
    const held = since === undefined ? 0 : Math.max(0, Date.now() - since);
    const t = setTimeout(() => {
      micHold.release();
      setMicReleased(true);
    }, Math.max(0, micHold.DESKTOP_MIC_HOLD_MS - held));
    return () => clearTimeout(t);
  }, [frozen, since]);

  /** One tap, not an error (§4.3): a re-acquire can fail — something else
   *  has the device — and the honest answer to that is to offer the tap
   *  again, not to explain a failure nobody can act on differently. */
  const reacquireMic = async () => {
    const track = await micHold.ensure();
    setReacquireFailed(track === null);
    if (track !== null) setMicReleased(false);
  };

  // Driven by the ladder alone, not by `frozen`: the ladder's own state
  // already goes quiet the moment it stands down, so a freeze that ends can
  // never leave a countdown to a retry that will not happen ticking through
  // the exit fade.
  const retry = retryText(ladder ?? null, now);

  if (!presence.mounted) return null;

  return (
    <div
      ref={presence.ref}
      // Above every other layer in the app, info panel (z-60) and tooltip
      // (z-70) included: a freeze holds whatever was on screen, and a panel
      // left open across a drop is exactly the surface that would otherwise
      // still look live.
      className={`fixed inset-0 z-[80] flex flex-col items-center justify-center gap-lg px-2xl ${phaseClass('fade', presence.phase, presence.instant)}`}
      style={{ paddingTop: 'env(safe-area-inset-top)', paddingBottom: 'env(safe-area-inset-bottom)' }}
    >
      {/* The scrim is its own layer so the content above it stays at full
          value — the app is dimmed, what this has to say is not. */}
      <div aria-hidden className="absolute inset-0" style={{ background: 'var(--bg)', opacity: 0.7 }} />

      <div className="relative flex flex-col items-center gap-sm">
        <Face activity="reconnecting" role="title" />
        <Plinth activity="reconnecting" />
      </div>

      <div className="relative flex flex-col items-center gap-xs">
        {/* The word as the floating bar draws it — same table, same colour
            function, same treatment (VoiceBar.tsx:420-436). Two surfaces
            must never disagree about what vori is doing, and that includes
            what the state looks like, not only what it is called. */}
        <span
          className="font-mono text-label font-semibold uppercase"
          style={{ color: stateColorVar('reconnecting'), letterSpacing: '0.5px' }}
        >
          {STATE_WORD.reconnecting}
        </span>
        <span className="font-mono text-heading text-fg" aria-label={`held for ${elapsedText(elapsed)}`}>
          {elapsedText(elapsed)}
        </span>
        <span role="status" className="text-center text-body text-fg-muted">
          {micReleased
            ? 'holding your place — the microphone was released'
            : 'holding your place — the mic is still yours'}
        </span>
        {retry !== null && (
          // Not a `role="status"`: the mic line above already is one, and two
          // live regions in the same block is a screen reader reading over
          // itself once a second. It is visible text, which is where this
          // belongs — otherwise nothing visible says a retry is happening.
          <span className="font-mono text-label text-fg-faint">{retry}</span>
        )}
        {onRetryNow && canRetryNow(ladder ?? null) && (
          // Directly under the line it acts on, so "attempt 4 in 26s" and
          // the way to stop waiting 26 s read as one thing. Secondary, not
          // primary: the ladder is already doing this by itself and will
          // get there without a tap — this only makes it sooner.
          <Button variant="secondary" size="compact" onClick={onRetryNow}>
            Try now
          </Button>
        )}
        {micReleased && (
          <Button variant="secondary" size="compact" onClick={reacquireMic}>
            {reacquireFailed ? 'Still busy — try again' : 'Take the microphone back'}
          </Button>
        )}
      </div>

      {/* Ends the session, so it asks first — same typed-confirm step as the
          top bar's Disconnect. Re-pairing needs the QR at the computer, and an
          accidental end from a held picture is the costliest one. */}
      {onEnd && (
        <>
          <Button variant="danger" onClick={() => setConfirmingEnd(true)} className="relative">
            End session
          </Button>
          <DisconnectConfirm open={confirmingEnd} onClose={() => setConfirmingEnd(false)} onConfirm={onEnd} />
        </>
      )}
    </div>
  );
}
