/**
 * Reopening the app (remote PWA §4.1a): what to do when a phone that has
 * paired before arrives with no token and the rejoin doesn't land first
 * time. The policy is a pure function for the same reason reconnect.ts's
 * `decide` is one — it is the part with the judgement in it, and it can
 * be read in a test rather than in a phone.
 *
 * This is NOT the reconnect ladder and must not be routed through it: the
 * ladder answers a live session dropping, keeps its ~2-minute window, and
 * knows about the mic and the page being backgrounded. This answers a cold
 * app open with somebody watching the screen, where the only question is
 * whether the server said anything.
 */

import { MAX_DELAY_MS } from './reconnect';

/**
 * The wait before each retry, in ms. The first try is free, so this is
 * four tries across about fourteen seconds — short, because someone is
 * holding the phone watching it, unlike the ladder's window for a session
 * that dropped in a pocket.
 *
 * A FIRST GUESS, not a measured one. There is no precedent for this
 * trigger in the codebase; revisit it once there is real use to look at.
 */
export const COLD_OPEN_BACKOFF_MS = [2000, 4000, 8000];

/**
 * And the cadence once that budget is spent but the window is still open —
 * the reconnect ladder's own ceiling, not a second number invented here.
 * Nobody is watching this one: it is the phone quietly trying the door of a
 * room the Mac is holding, for as long as it is held.
 */
export const COLD_OPEN_HOLD_MS = MAX_DELAY_MS;

export interface ColdOpenSignals {
  /** the attempt's outcome — 'ok' never reaches here */
  result: 'refused' | 'failed';
  /** did the server answer at all? a refusal it never sent is not one */
  answered: boolean;
  /** how many retries have already been spent */
  attempt: number;
  /**
   * Is the window this phone was let into still open (connect.ts's
   * `insideWindow`)? False also means "no window is known" — the degraded
   * case, which behaves exactly as this policy did before windows existed.
   */
  insideWindow: boolean;
}

export type ColdOpenDecision =
  | { action: 'retry'; delayMs: number }
  /** the session is gone — say so, and show the scanner */
  | { action: 'give_up'; reason: 'ended' }
  /** never got an answer — a different sentence, a different thing to do */
  | { action: 'give_up'; reason: 'unreachable' }
  /**
   * The server refused, but this phone's window has not run out: stop
   * trying by itself and offer the way back, WITHOUT reaching for the
   * camera and without letting go of the credential. A third ending
   * because it is a third fact — the session is not over, and this is not
   * the network being quiet.
   */
  | { action: 'give_up'; reason: 'held' };

export function decideColdOpen(s: ColdOpenSignals): ColdOpenDecision {
  // A definite no is still not worth retrying on a loop — this codebase
  // refuses to treat a clean refusal as transient, and it is right to. What
  // changed is what a definite no MEANS while the window is open: not "that
  // session has ended", which sends the phone to the scanner and throws the
  // credential away, but "couldn't get back in just now" — with everything
  // needed to try again still in hand.
  if (s.result === 'refused' && s.answered) {
    return { action: 'give_up', reason: s.insideWindow ? 'held' : 'ended' };
  }
  const delayMs = COLD_OPEN_BACKOFF_MS[s.attempt];
  if (delayMs !== undefined) return { action: 'retry', delayMs };
  // The watched-phone budget is spent. Somebody standing at the Mac has
  // seen enough; a phone whose window is still open has not, because
  // silence is not an ending and the Mac is holding the room regardless.
  // This is the case that used to send a phone reloaded mid-drive to the
  // camera scanner fourteen seconds in, abandoning a session with hours
  // left on it.
  if (s.insideWindow) return { action: 'retry', delayMs: COLD_OPEN_HOLD_MS };
  return { action: 'give_up', reason: 'unreachable' };
}
