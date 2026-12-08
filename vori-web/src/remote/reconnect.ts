/**
 * The peer-connection reconnect ladder.
 * Originally a straight port of vori-server `packages/client/src/reconnect/
 * {policy,driver}.ts`. The driver's shape survives; its policy has been
 * deliberately reversed (task B1) and the
 * note below says what it used to be, because a reversal nobody records
 * gets quietly re-introduced.
 *
 * It owns drops of the RTCPeerConnection itself (a WiFi handover, a dead
 * tunnel), not the state channel: each time an attempt succeeds the caller
 * hands `Connection.bindTransport` the fresh channel and the state layer
 * goes syncing → live on it. `Connection`'s own WebSocket ladder never runs
 * for the remote path — two ladders on one drop would fight.
 */

// ── policy ───────────────────────────────────────────────────────────
// It retries forever. There is no window, and nothing this module can
// observe ends a session.
//
// What that replaced, stated because the reversal IS the module: the ported
// policy gave up two ways. A 120 s window ended the session with Tone C, and
// "mic taken or page backgrounded" was read as a DELIBERATE interruption
// that ended it silently and waited for a tap.
// The occasion was a drop in a car: the app tore the session
// down and released the microphone, and the car radio took it. A fixed
// window only moves that failure later — thirty seconds in a tunnel and the
// radio takes the mic anyway. And the two "deliberate" signals were wrong on
// their own terms even before that: "mic taken" means another app took it,
// which is a reason to take it back when it comes free, not a reason to end
// a session; "backgrounded" means the user opened Maps.
// A session now ends on exactly two things, and neither is a clock this
// module runs: the user ends it, or the server reports the pairing window is gone
// (PairGate, task B4). Both are facts arriving from outside.
// The cost is real, so it is written down rather than discovered later: one
// attempt is a pair POST, an offer POST and up to a 30 × 1 s answer poll, so
// a cycle against a Mac that never answers is ~35 s of work plus up to 30 s
// of backoff — roughly 2,000 requests to remote.vori.dev over an hour of
// tunnel. That is the price of not losing the user's sentence, and it is paid by
// one phone.

export const BASE_DELAY_MS = 1000;
export const MAX_DELAY_MS = 30_000;

export interface ReconnectSignals {
  /** Retry attempts already made since the drop. */
  attempt: number;
}

/**
 * One member, on purpose. The give-up arms are gone and the type is kept as
 * a union of one so that adding a second ending has to be written HERE,
 * where the reasoning above is, rather than slipped into the driver.
 */
export type ReconnectDecision = { action: 'retry'; delayMs: number };

/** 1s, 2s, 4s… capped at 30s (spec §8.5). */
export function retryDelayMs(attempt: number): number {
  return Math.min(BASE_DELAY_MS * 2 ** attempt, MAX_DELAY_MS);
}

/**
 * Near-trivial now, and kept anyway: it is the one named place a "stop
 * trying" could ever be written, so its absence is visible in one function
 * instead of being an argument about what the driver does.
 */
export function decide(s: ReconnectSignals): ReconnectDecision {
  return { action: 'retry', delayMs: retryDelayMs(s.attempt) };
}

// ── driver ───────────────────────────────────────────────────────────
// The thin driver: wires the policy to browser events and a retry callback.
// All decisions live in the policy; this part only keeps time and listens.
// ONE ATTEMPT AT A TIME. The policy says how long to wait
// between attempts; the driver is what guarantees that an attempt gets to
// finish inside that wait. It did not, and the evidence is in
// `~/.vori/remote-log.jsonl`: ten consecutive cycles of
// `peer_state connecting` → `peer_superseded (state connecting)` →
// `peer_drop lived_s=-1`, a fresh offer every ~21 s and not one of the ten
// ever reaching `connected`. Every retry was a new offer at a Mac still
// mid-handshake with the last one, and the Mac's `_adopt_offer` supersedes
// on a new offer. The retry was killing the connection it was retrying for.
//
// Two rules, and they are the whole of it: `begin()` is a no-op while a
// ladder is live, so the backoff a storm has earned is never rewound and a
// re-reported drop cannot put a second attempt beside the first; and
// `stop()` aborts the attempt in flight rather than pretending it is gone,
// so `abort()` can hand a caller a ladder that has actually let go.

/** What the ladder is doing, for the surface that has to say so. */
export interface LadderState {
  /** Attempts made since this drop. */
  attempt: number;
  /** True while an attempt is running. */
  inFlight: boolean;
  /**
   * When the next attempt is due, as `Date.now()` ms — so a surface can
   * count down to it without knowing anything else. Null while one is in
   * flight, and null while the ladder is parked (hidden page).
   */
  retryAt: number | null;
}

/**
 * Three members. There was a fourth and a fifth — `onGaveUp` (the 120 s
 * window) and `onWaitForUser` (the mic taken or the page hidden), plus the
 * `micHeld` signal the second one read. Both are gone: nothing this driver
 * can observe ends a session, so there is nowhere left for it to report one
 * ending. `onState` is not a fourth ending creeping back in — it reports,
 * it does not decide.
 */
export interface DriverDeps {
  /**
   * One reconnect attempt. Resolves what happened; never throws.
   *
   * The signal fires when the ladder gives THIS attempt up — a deliberate
   * end, or a caller that is about to make an attempt of its own — and the
   * attempt is expected to stop its own work on it rather than finish into
   * a connection nobody is waiting for. A driver cannot cancel an `await`
   * from the outside; it can only say when, and this is that.
   */
  attempt(signal: AbortSignal): Promise<'ok' | 'refused' | 'failed'>;
  onRefused(): void; // credential dead — refusal already dispatched upstream
  /** Optional so a test can drive the ladder with nothing watching it. */
  onState?(state: LadderState): void;
}

export interface ReconnectDriver {
  /**
   * A drop was detected while connected. Starts the ladder — and is a
   * no-op for as long as one is already running, which is the point: a
   * second report of the same drop must not restart the backoff or put a
   * second attempt beside the one in flight (`stop()` is the only way a
   * ladder ends).
   */
  begin(): void;
  /**
   * The user tapped "try now" on the held picture.
   * The same act as `onNetworkBack`, from a person instead of an event, and
   * for the same reason: the backoff caps at 30 s, and somebody who KNOWS
   * the network is back — the user walked out of the lift, they turned Wi-Fi back
   * on — should not have to watch half a minute of countdown to find out.
   * `online` and the Network Information API's `change` cover the cases the
   * browser can see; this covers the ones it cannot, which on iOS Safari is
   * most of them (there is no Network Information API there at all).
   *
   * What it deliberately does NOT do is reset the attempt count. Bringing
   * the next rung forward is not the same as starting the ladder again, and
   * a button that rewound the backoff would let a person tapping it hammer
   * the relay at one attempt a second — exactly what the policy note above
   * refuses to do for a flapping network.
   */
  retryNow(): void;
  /**
   * The session is deliberately over (or re-established) — stand down, and
   * end the attempt in flight now rather than leave it running behind a
   * ladder that no longer exists to hear its answer.
   */
  stop(): void;
  /**
   * `stop()`, and resolve once an in-flight attempt has actually let go.
   * The "or explicitly abort it and wait a moment" arm: a caller that is
   * about to make an attempt of its own waits on this first, so two offers
   * can never be in the air at the same Mac.
   */
  abort(): Promise<void>;
}

/**
 * `navigator.connection`, where it exists. Safari on iOS does not implement
 * the Network Information API at all, which is why this is a nullable lookup
 * with optional-call listeners rather than a hard dependency: on the one
 * device this app actually runs on, `online` is the signal that fires and
 * this one is a bonus on everything else.
 */
function connectionInfo(): EventTarget | null {
  const conn = (navigator as { connection?: EventTarget }).connection;
  return conn && typeof conn.addEventListener === 'function' ? conn : null;
}

/**
 * One attempt that may be in flight, or null. `run()` is the only thing
 * that creates one and it refuses while this is set, so two attempts can
 * never be in the air at once — by construction rather than by a rule
 * someone has to remember. `settled` is what lets a caller that is about to
 * make an attempt of its own wait for this one to have let go (`abort()`).
 */
interface Attempt {
  controller: AbortController;
  settled: Promise<void>;
}

export function createReconnectDriver(deps: DriverDeps): ReconnectDriver {
  let timer: ReturnType<typeof setTimeout> | null = null;
  let active = false;
  let attempt = 0;
  let running: Attempt | null = null;
  /** True while a runner is parked on `running`, so the park cannot
   *  multiply into one parked runner per spurious `run()`. */
  let parked = false;
  /** When the rung now being served out lands, for `onState`. */
  let retryAt: number | null = null;
  // Bumped by every stop(). An attempt that is ended (or abandoned) resolves
  // into a ladder that is no longer its own, and must not increment the new
  // ladder's attempt count or schedule beside its timer. Between that and
  // `running` this is the only generation logic left: `begin()` no longer
  // restarts a live ladder, so the "restarted under an in-flight attempt"
  // case the old comment here described cannot arise.
  let generation = 0;

  function report(): void {
    deps.onState?.({
      attempt,
      inFlight: running !== null,
      retryAt,
    });
  }

  function clearTimer(): void {
    if (timer !== null) clearTimeout(timer);
    timer = null;
    retryAt = null;
  }

  function stop(): void {
    active = false;
    generation += 1;
    clearTimer();
    // Ended, not abandoned. An attempt left running behind a ladder that is
    // over is the one thing this driver can no longer see or account for: it
    // keeps its own `RTCPeerConnection`, and — for the length of its own
    // timeout — a posted offer the Mac is still mid-handshake with. The
    // signal is how a driver stops a promise it cannot await.
    running?.controller.abort();
    document.removeEventListener('visibilitychange', onVisibility);
    window.removeEventListener('online', onNetworkBack);
    connectionInfo()?.removeEventListener?.('change', onNetworkBack);
    report();
  }

  function hidden(): boolean {
    return document.visibilityState !== 'visible';
  }

  function onVisibility(): void {
    if (!active) return;
    if (hidden()) {
      // Park. The freeze stays exactly as it is — this pauses the retrying,
      // it does not end anything, and the attempt count is kept so coming
      // back doesn't restart the backoff from one second.
      //
      // A hidden page's timers are suspended on iOS anyway; clearing the
      // pending one makes that deliberate rather than incidental, and on a
      // desktop browser (where they are not suspended) it is the only thing
      // that actually stops the requests.
      clearTimer();
      report();
      return;
    }
    // Back in the foreground. Resume now rather than serving out a wait that
    // may be 30 s long: the user is looking at the frozen screen, and no attempts
    // were spent while parked, so there is nothing to back off from. The
    // count is untouched, so if this one fails the ladder carries on where
    // it was.
    //
    // Only from a genuine park — an attempt that was in flight across the
    // switch is left to finish and will schedule the next one itself. (And
    // it will: `park()`, not this, is what re-arms a ladder whose rung is
    // still in the air.)
    if (timer === null && running === null) schedule(0);
  }

  /**
   * The network came back — `online`, or the Network Information API's
   * `change` (a Wi-Fi to cellular handover, which fires `change` and never
   * `online` because the phone was never offline).
   * The backoff caps at 30 s, so a drop that happened in a
   * tunnel spends up to half a minute asleep after the signal returns. The user
   * is looking at a frozen screen for that whole half minute with a
   * perfectly good network, which reads as the app being broken. Nothing
   * here overrides the ladder's own reasoning: it does not reset the
   * attempt count (so a network that flaps cannot be used to hammer the
   * relay at one attempt a second), it only brings the NEXT attempt
   * forward to now.
   */
  function onNetworkBack(): void {
    if (!active || hidden()) return;
    if (timer === null || running !== null) return;
    schedule(0);
  }

  function schedule(delayMs: number): void {
    clearTimer();
    const gen = generation;
    retryAt = Date.now() + delayMs;
    report();
    timer = setTimeout(() => {
      timer = null;
      retryAt = null;
      if (gen === generation) run();
    }, delayMs);
  }

  /**
   * Wait for the attempt in flight to have let go, then take the rung this
   * ladder is on now. The one case that reaches here is a ladder restarted
   * while its predecessor's attempt was still settling — `stop()` ends that
   * attempt on the spot, but "on the spot" is not "before the next statement
   * runs", and starting beside it is the whole defect. One parked runner at
   * a time, so a spurious `run()` cannot chain into a queue of them.
   */
  function park(): void {
    if (parked || running === null) return;
    parked = true;
    void running.settled.then(() => {
      parked = false;
      if (active && running === null && timer === null) tick();
    });
  }

  function run(): void {
    if (!active) return;
    // ONE ATTEMPT AT A TIME. Not a style preference: two attempts in the air
    // are two offers to the same Mac, and the Mac supersedes the first peer
    // with the second offer — so the connection that might have landed is
    // thrown away by our own retry. Live: ten consecutive
    // `peer_superseded` rows with the Mac still `connecting`, none of them
    // ever reaching `connected`.
    if (running !== null) {
      park();
      return;
    }
    const gen = generation;
    const self: Attempt = { controller: new AbortController(), settled: Promise.resolve() };
    running = self;
    report();
    // The `.catch` is the ladder's whole survival. DriverDeps promises
    // `attempt()` "never throws", and an implementation can fail to honour
    // it: a bare `await fetch(...)` REJECTS on any network-level failure —
    // DNS, no route, connection reset, a captive portal. Without this line
    // that rejection killed the ladder dead: `.then` never runs, so
    // `attempt` is never incremented and the ladder is never rescheduled,
    // and the UI sits looking like it is still trying.
    //
    // And the first retry lands one second after the drop, when the radio is
    // still down — which is WHY the drop happened. The worst possible
    // moment, which is what made this fire on most real drops.
    //
    // A rejection is treated as 'failed', never 'refused', and that
    // distinction is load-bearing: 'refused' clears the stored credential,
    // and a credential thrown away over a moment of bad network can only be
    // replaced by scanning a fresh QR.
    //
    // `deps.attempt` is allowed to throw synchronously as well as reject —
    // an implementation that builds its promise badly is not this driver's
    // business, and a synchronous throw used to escape past the `.catch`
    // below entirely. The IIFE makes both the same shape.
    self.settled = (async () => {
      let outcome: 'ok' | 'refused' | 'failed';
      try {
        outcome = await deps.attempt(self.controller.signal);
      } catch {
        outcome = 'failed';
      }
      // This attempt is over: it is no longer the one in flight, whatever
      // happens next. Cleared before the generation test so a parked runner
      // waiting on `settled` finds a free ladder either way.
      if (running === self) running = null;
      // An attempt this ladder has ended or replaced. Its outcome belongs to
      // nobody — but it does NOT get to move the ladder it is no longer part
      // of. (It also carries no verdict the caller has not already had: an
      // abort resolves as 'failed', which is never a reason to clear the
      // credential.)
      if (gen !== generation) return;
      if (!active) return;
      if (outcome === 'ok') {
        stop();
        return;
      }
      if (outcome === 'refused') {
        stop();
        deps.onRefused();
        return;
      }
      attempt += 1;
      tick();
    })();
  }

  function tick(): void {
    if (!active) return;
    // Hidden: park instead of scheduling. onVisibility resumes it.
    if (hidden()) return;
    schedule(decide({ attempt }).delayMs);
  }

  return {
    begin(): void {
      // IDEMPOTENT WHILE A LADDER IS LIVE, and that is the fix.
      // `begin()` used to `stop()` first — which set `inFlight = false` while
      // an attempt was genuinely still running — then reset `attempt = 0`
      // and arm a fresh 1 s timer. So a gate that reported the same drop
      // twice, or a `failed` that landed behind a freeze, posted a NEW offer
      // one second later into a handshake that had not finished. The Mac
      // supersedes on a new offer, so the retry killed the connection it was
      // retrying for; ten times in a row in one session.
      //
      // A ladder ends when it succeeds (`ok`), when the server refuses, or
      // on `stop()`. A second report of the same drop is not one of those.
      if (active) return;
      active = true;
      attempt = 0;
      document.addEventListener('visibilitychange', onVisibility);
      window.addEventListener('online', onNetworkBack);
      connectionInfo()?.addEventListener?.('change', onNetworkBack);
      // The previous ladder's attempt may still be settling (we ended it).
      // Take the first rung the moment it has, rather than beside it.
      if (running !== null) {
        park();
        return;
      }
      tick();
    },
    retryNow(): void {
      if (!active) return;
      // Parked. A tap cannot arrive from a hidden page, so this is here to
      // make the function honest on its own rather than to catch a real
      // case: resuming a parked ladder is `onVisibility`'s job, and it does
      // it the moment the user looks.
      if (hidden()) return;
      // ONE ATTEMPT AT A TIME, and a tap is not an exception to it. An
      // attempt already in the air is the very thing the user is asking for; a
      // second offer beside it is the storm, where our own retry
      // superseded the peer it was retrying for. So the tap is a no-op
      // while one is running — and the line above it on the overlay
      // already reads "trying now", so nothing is hidden by that.
      // ONE ATTEMPT AT A TIME, said at the door. `run()` is what actually
      // guarantees it — it parks rather than starting a second attempt,
      // and removing this line changes no observable behaviour — but an
      // attempt already in the air is the very thing the user is asking for, so
      // the honest shape of the tap is "nothing to do" rather than a trip
      // through the park path for a spurious `onState` at the end of it.
      // The line above it on the overlay already reads "trying now", and
      // the button is not drawn in that state at all.
      if (running !== null) return;
      schedule(0);
    },
    stop,
    async abort(): Promise<void> {
      stop();
      const held = running;
      if (held !== null) await held.settled;
    },
  };
}
