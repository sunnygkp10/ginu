/**
 * The reopen policy (remote PWA §4.1a) — dead, unreachable, and the end
 * of the budget, the way reconnect.test.ts reads its own `decide`.
 * And, the fourth answer: the window is still open. Every
 * case below is stated twice, once each side of that, because the whole
 * ruling is that those two situations are not the same situation.
 */
import { describe, expect, test } from 'vitest';
import { COLD_OPEN_BACKOFF_MS, COLD_OPEN_HOLD_MS, decideColdOpen } from './coldopen';

/** No window known — a credential from before windows existed, or a server
 *  that doesn't send one. Every assertion under this is the behaviour that
 *  shipped before the window did, unchanged. */
const closed = { insideWindow: false };
const open = { insideWindow: true };

describe('a server that answered', () => {
  test('the session is gone — no retry, whatever the attempt', () => {
    expect(decideColdOpen({ result: 'refused', answered: true, attempt: 0, ...closed })).toEqual({
      action: 'give_up',
      reason: 'ended',
    });
    expect(decideColdOpen({ result: 'refused', answered: true, attempt: 2, ...closed })).toEqual({
      action: 'give_up',
      reason: 'ended',
    });
  });

  test('inside the window it is not an ending — the phone keeps its way back', () => {
    expect(decideColdOpen({ result: 'refused', answered: true, attempt: 0, ...open })).toEqual({
      action: 'give_up',
      reason: 'held',
    });
    expect(decideColdOpen({ result: 'refused', answered: true, attempt: 2, ...open })).toEqual({
      action: 'give_up',
      reason: 'held',
    });
  });
});

describe('a server that said nothing', () => {
  test('retries on the budget, 2s then 4s then 8s', () => {
    expect(decideColdOpen({ result: 'refused', answered: false, attempt: 0, ...closed })).toEqual({
      action: 'retry',
      delayMs: 2000,
    });
    expect(decideColdOpen({ result: 'refused', answered: false, attempt: 1, ...closed })).toEqual({
      action: 'retry',
      delayMs: 4000,
    });
    expect(decideColdOpen({ result: 'refused', answered: false, attempt: 2, ...closed })).toEqual({
      action: 'retry',
      delayMs: 8000,
    });
  });

  test('the budget ends, and it ends on a different sentence', () => {
    expect(
      decideColdOpen({ result: 'refused', answered: false, attempt: COLD_OPEN_BACKOFF_MS.length, ...closed }),
    ).toEqual({ action: 'give_up', reason: 'unreachable' });
  });

  test('about fourteen seconds of patience in total', () => {
    expect(COLD_OPEN_BACKOFF_MS.reduce((a, b) => a + b, 0)).toBe(14_000);
  });

  test('the budget never ends while the window is open — it just slows down', () => {
    // The failure this exists to stop: a phone reloaded mid-drive gave up
    // fourteen seconds in and went to the camera scanner, abandoning a
    // session with hours left on it.
    for (const attempt of [COLD_OPEN_BACKOFF_MS.length, 20, 2000]) {
      expect(decideColdOpen({ result: 'refused', answered: false, attempt, ...open })).toEqual({
        action: 'retry',
        delayMs: COLD_OPEN_HOLD_MS,
      });
    }
  });

  test('it holds at the reconnect ladder\'s own ceiling, not a new number', () => {
    expect(COLD_OPEN_HOLD_MS).toBe(30_000);
  });
});

describe('a pairing that worked but a connection that did not', () => {
  test("'failed' rides the same budget — it never got an answer either", () => {
    expect(decideColdOpen({ result: 'failed', answered: false, attempt: 0, ...closed })).toEqual({
      action: 'retry',
      delayMs: 2000,
    });
    expect(decideColdOpen({ result: 'failed', answered: true, attempt: 1, ...closed })).toEqual({
      action: 'retry',
      delayMs: 4000,
    });
    expect(decideColdOpen({ result: 'failed', answered: false, attempt: 3, ...closed })).toEqual({
      action: 'give_up',
      reason: 'unreachable',
    });
  });

  test('and inside the window it keeps riding it', () => {
    expect(decideColdOpen({ result: 'failed', answered: true, attempt: 3, ...open })).toEqual({
      action: 'retry',
      delayMs: COLD_OPEN_HOLD_MS,
    });
  });
});
