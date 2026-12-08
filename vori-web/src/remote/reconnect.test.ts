/**
 * The ladder's tests, rewritten for task B1: the policy no longer gives up, so
 * the old file's give-up and wait-for-user cases were not adjusted, they were
 * the thing removed.
 *
 * What is asserted here is what a person in a car would see: attempts keep
 * being made, long past the two minutes that used to be the whole budget;
 * switching to another app pauses them and coming back resumes them at once
 * without throwing away the backoff; and a dead credential still ends it,
 * because that is the server saying no rather than a clock running out.
 * Nothing below reads a flag inside the driver.
 */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import {
  createReconnectDriver, decide, MAX_DELAY_MS, retryDelayMs,
} from './reconnect';

/** The window the ladder used to die at. Kept only to assert we outlive it. */
const OLD_WINDOW_MS = 120_000;

describe('the backoff ladder', () => {
  test('1s, 2s, 4s… capped at 30s', () => {
    expect(retryDelayMs(0)).toBe(1000);
    expect(retryDelayMs(1)).toBe(2000);
    expect(retryDelayMs(2)).toBe(4000);
    expect(retryDelayMs(3)).toBe(8000);
    expect(retryDelayMs(4)).toBe(16000);
    expect(retryDelayMs(5)).toBe(30000); // 32s capped
    expect(retryDelayMs(10)).toBe(30000);
  });
});

describe('the policy never gives up', () => {
  test('every attempt count, however large, still says retry', () => {
    for (const attempt of [0, 1, 5, 7, 50, 5_000, 1_000_000]) {
      const d = decide({ attempt });
      expect(d.action).toBe('retry');
      expect(d.delayMs).toBeGreaterThan(0);
      expect(d.delayMs).toBeLessThanOrEqual(MAX_DELAY_MS);
    }
  });
});

// The driver reads `document.visibilityState` and registers a visibility
// listener. There is no DOM in this project's vitest environment, and one
// object with a real listener list is a truer stub than jsdom for what is
// being asserted here.
const listeners = new Set<() => void>();
const fakeDocument = {
  visibilityState: 'visible' as DocumentVisibilityState,
  addEventListener: (_type: string, fn: () => void) => {
    listeners.add(fn);
  },
  removeEventListener: (_type: string, fn: () => void) => {
    listeners.delete(fn);
  },
};

/** What the OS does when the user switches to Maps, and when the user comes back. */
function setVisibility(v: DocumentVisibilityState): void {
  fakeDocument.visibilityState = v;
  for (const fn of [...listeners]) fn();
}

function rig(attempt: (signal?: AbortSignal) => Promise<'ok' | 'refused' | 'failed'>) {
  // One counter, because there is one way out. `onRefused` is the whole of
  // the driver's reporting surface now (task B2 deleted `onGaveUp` and
  // `onWaitForUser`), so "the ladder never ends the session on its own" is
  // asserted as this staying at zero however long the clock runs.
  const calls = { refused: 0 };
  const attempts: number[] = [];
  const started = Date.now();
  const driver = createReconnectDriver({
    attempt: (signal) => {
      attempts.push(Date.now() - started);
      return attempt(signal);
    },
    onRefused: () => {
      calls.refused += 1;
    },
  });
  return { driver, calls, attempts };
}

/** Advance the clock a second at a time, flushing microtasks as we go. */
async function runFor(ms: number): Promise<void> {
  for (let i = 0; i < ms / 1000; i += 1) {
    await vi.advanceTimersByTimeAsync(1000);
  }
}

const alwaysFails = () => Promise.resolve('failed' as const);

beforeEach(() => {
  listeners.clear();
  fakeDocument.visibilityState = 'visible';
  vi.stubGlobal('document', fakeDocument);
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('a drop in a tunnel', () => {
  test('it is still trying ten minutes later', async () => {
    const { driver, calls, attempts } = rig(alwaysFails);
    driver.begin();
    await runFor(10 * 60_000);

    // The first eight, by the clock. The eighth is the one that matters:
    // at 121s it lands past the 120s window that used to end the session.
    expect(attempts.slice(0, 8)).toEqual([
      1000, 3000, 7000, 15_000, 31_000, 61_000, 91_000, 121_000,
    ]);
    // Then one every 30s to the end of the ten minutes, and nothing has
    // ended: no give-up, no wait-for-user, no refusal.
    expect(attempts.at(-1)).toBeGreaterThan(9 * 60_000);
    expect(calls).toEqual({ refused: 0 });

    // And the next one is already on the books.
    const before = attempts.length;
    await runFor(60_000);
    expect(attempts.length).toBeGreaterThan(before);

    driver.stop();
  });

  // "An ended microphone is not a reason to stop" used to be asserted here
  // against the driver's `micHeld` signal. The signal no longer exists to
  // report anything to (task B2), so the fact moved up to where it can still
  // be observed: PairGate.test.tsx drops a session with the mic already
  // ended and asserts the ladder starts anyway.

  test('stop() means stop — no attempt survives a deliberate end', async () => {
    const { driver, attempts } = rig(alwaysFails);
    driver.begin();
    await runFor(60_000);
    const before = attempts.length;

    driver.stop();
    await runFor(5 * 60_000);
    expect(attempts).toHaveLength(before);
  });
});

describe('switching to another app', () => {
  test('hidden pauses the ladder; visible resumes it without restarting the backoff', async () => {
    const { driver, calls, attempts } = rig(alwaysFails);
    driver.begin();
    // 1s, 2s, 4s, 8s, 16s, then 30s apart — by 40s the delay is at its cap.
    await runFor(40_000);
    expect(attempts).toEqual([1000, 3000, 7000, 15_000, 31_000]);

    // The user opens Maps.
    setVisibility('hidden');
    await runFor(5 * 60_000);
    expect(attempts).toHaveLength(5); // five minutes, not one request
    expect(calls).toEqual({ refused: 0 });

    // The user comes back. Not in thirty seconds — now.
    setVisibility('visible');
    await vi.advanceTimersByTimeAsync(1);
    expect(attempts).toHaveLength(6);
    const resumedAt = attempts[5]!;

    // That one fails too, and the wait after it is still the capped 30s the
    // ladder had reached — coming back does not rewind it to one second.
    await runFor(29_000);
    expect(attempts).toHaveLength(6);
    await runFor(2_000);
    expect(attempts).toHaveLength(7);
    expect(attempts[6]! - resumedAt).toBeGreaterThanOrEqual(MAX_DELAY_MS);

    driver.stop();
  });

  test('the network coming back brings the next attempt forward to now', async () => {
    // The half of the lockout that is about waiting: the
    // backoff caps at 30 s, so a drop that happened because the user walked into
    // a tunnel spends up to half a minute asleep AFTER the signal returns.
    // The user is looking at a frozen screen the whole time with four bars.
    const { driver, attempts } = rig(alwaysFails);
    driver.begin();
    await runFor(40_000);
    expect(attempts).toEqual([1000, 3000, 7000, 15_000, 31_000]);

    // Out of the tunnel. Not in thirty seconds — now.
    await runFor(10_000);
    const before = attempts.length;
    window.dispatchEvent(new Event('online'));
    await vi.advanceTimersByTimeAsync(1);
    expect(attempts).toHaveLength(before + 1);

    // And it does not rewind the backoff: the wait after that attempt is
    // still the capped 30 s the ladder had climbed to, so a network that
    // flaps cannot be turned into one request a second at the relay.
    const resumedAt = attempts.at(-1)!;
    await runFor(29_000);
    expect(attempts.at(-1)).toBe(resumedAt);
    await runFor(2_000);
    expect(attempts.at(-1)! - resumedAt).toBeGreaterThanOrEqual(MAX_DELAY_MS);

    driver.stop();
  });

  test('a network event after a deliberate end wakes nothing', async () => {
    const { driver, attempts } = rig(alwaysFails);
    driver.begin();
    await runFor(10_000);
    const before = attempts.length;

    driver.stop();
    window.dispatchEvent(new Event('online'));
    await runFor(60_000);
    expect(attempts).toHaveLength(before);
  });

  test('a drop noticed while hidden waits, and goes as soon as the user looks', async () => {
    const { driver, attempts } = rig(alwaysFails);
    setVisibility('hidden');
    driver.begin();
    await runFor(2 * 60_000);
    expect(attempts).toHaveLength(0);

    setVisibility('visible');
    await vi.advanceTimersByTimeAsync(1);
    expect(attempts).toHaveLength(1);

    driver.stop();
  });

  test('coming back mid-attempt does not fire a second one on top of it', async () => {
    // A slow attempt (the answer poll runs up to 30s) spanning an app
    // switch. Resuming has to leave it alone: two attempts in flight is two
    // offers to the same Mac, and the loser's peer is the one we keep.
    let settle!: (o: 'failed') => void;
    const { driver, attempts } = rig(
      () => new Promise<'failed'>((res) => {
        settle = res;
      }),
    );
    driver.begin();
    await vi.advanceTimersByTimeAsync(1000);
    expect(attempts).toHaveLength(1);

    setVisibility('hidden');
    await runFor(60_000);
    setVisibility('visible');
    await runFor(60_000);
    expect(attempts).toHaveLength(1);

    settle('failed');
    await runFor(2_000);
    expect(attempts).toHaveLength(2);

    driver.stop();
  });
});

describe('the try now tap', () => {
  // The other half of the lockout, and the half the
  // browser cannot fix for us: `online` and the Network Information API's
  // `change` bring the next attempt forward when the browser NOTICES the
  // network is back, and on iOS Safari there is no Network Information API
  // at all — a Wi-Fi to cellular handover never fires `online`, because the
  // phone was never offline. The user is the sensor there, so the user gets a button.

  test('a tap brings the next attempt forward, and does not rewind the backoff', async () => {
    const { driver, attempts } = rig(alwaysFails);
    driver.begin();
    await runFor(40_000);
    expect(attempts).toEqual([1000, 3000, 7000, 15_000, 31_000]);

    // Mid-rung, with 20s still on the clock. The user taps.
    await runFor(10_000);
    const before = attempts.length;
    driver.retryNow();
    await vi.advanceTimersByTimeAsync(1);
    expect(attempts).toHaveLength(before + 1);

    // The rung after it is still the capped 30s, NOT back to one second.
    // A button that reset the count would let somebody tapping it put one
    // request a second at the relay, which is the thing the policy refuses
    // to do for a network that flaps.
    const tappedAt = attempts.at(-1)!;
    await runFor(29_000);
    expect(attempts.at(-1)).toBe(tappedAt);
    await runFor(2_000);
    expect(attempts.at(-1)! - tappedAt).toBeGreaterThanOrEqual(MAX_DELAY_MS);

    driver.stop();
  });

  test('a tap while an attempt is in the air does not put a second one beside it', async () => {
    // The icestorm rule, held against the one new door into `schedule`.
    // Note what this does and does not prove: `run()`'s own park is what
    // guarantees it, and this test stays green with `retryNow`'s early
    // return deleted. It is a regression test of the BEHAVIOUR through the
    // whole driver — a tap can never become a second offer at the Mac —
    // not a proof of that one line.
    let settle!: (o: 'failed') => void;
    const { driver, attempts } = rig(
      () => new Promise<'failed'>((res) => {
        settle = res;
      }),
    );
    driver.begin();
    await vi.advanceTimersByTimeAsync(1000);
    expect(attempts).toHaveLength(1);

    // Tapped impatiently, several times, while the answer poll runs.
    driver.retryNow();
    driver.retryNow();
    driver.retryNow();
    await runFor(10_000);
    expect(attempts).toHaveLength(1);

    // And the ladder is not broken by having been tapped: the attempt it
    // was already running finishes and schedules the next one as normal.
    settle('failed');
    await runFor(3_000);
    expect(attempts).toHaveLength(2);

    driver.stop();
  });

  test('a tap after a deliberate end wakes nothing', async () => {
    const { driver, attempts } = rig(alwaysFails);
    driver.begin();
    await runFor(10_000);
    const before = attempts.length;

    driver.stop();
    driver.retryNow();
    await runFor(60_000);
    expect(attempts).toHaveLength(before);
  });

  test('a tap cannot resume a ladder parked behind a hidden page', async () => {
    // Unreachable from the UI — the button is not on screen to tap — and
    // asserted anyway, because `retryNow` is a public method on the driver
    // and the park rule belongs to the driver, not to whoever calls it.
    const { driver, attempts } = rig(alwaysFails);
    driver.begin();
    await runFor(10_000);
    const before = attempts.length;

    setVisibility('hidden');
    driver.retryNow();
    await runFor(60_000);
    expect(attempts).toHaveLength(before);

    // It is parked, not ended: looking at it still resumes it.
    setVisibility('visible');
    await vi.advanceTimersByTimeAsync(1);
    expect(attempts).toHaveLength(before + 1);

    driver.stop();
  });
});

describe('one attempt at a time', () => {
  /**
   * THE ICESTORM. `~/.vori/remote-log.jsonl` holds ten
   * consecutive cycles in one session: a fresh offer every ~21 s, and every
   * single one of them `peer_superseded` with the Mac still `connecting` —
   * a new offer arriving while the Mac was mid-handshake with the last one.
   * Not one of the ten ever reached `connected`.
   *
   * What the driver used to do with a second `begin()` is the half of that
   * it owns: `stop()` set `inFlight = false` while an attempt was genuinely
   * still running, then the restarted ladder armed a fresh 1 s timer from
   * `attempt = 0` — so the next offer was posted into a handshake that had
   * not finished, and the rung that might have landed was abandoned to a
   * generation nobody was watching any more.
   *
   * Stated as a person would: while one attempt is in flight, no second one
   * starts, however many times the gate reports the same drop.
   */
  test('a second begin() cannot put a fresh offer beside an in-flight attempt', async () => {
    let settle!: (o: 'failed') => void;
    const { driver, attempts } = rig(() => new Promise<'failed'>((res) => {
      settle = res;
    }));
    driver.begin();
    await vi.advanceTimersByTimeAsync(1000);
    expect(attempts).toHaveLength(1);

    // The same drop, reported again — twice, and long past the moment the
    // old ladder would have fired a second attempt beside the first.
    driver.begin();
    await runFor(60_000);
    driver.begin();
    await runFor(60_000);
    expect(attempts).toHaveLength(1);

    // The attempt is allowed to finish on its own terms. Only then is the
    // next rung taken, and it is the rung this ladder had reached.
    settle('failed');
    await runFor(2_000);
    expect(attempts).toHaveLength(2);
    expect(attempts[1]! - attempts[0]!).toBeGreaterThanOrEqual(retryDelayMs(1));

    driver.stop();
  });

  test('a repeated begin() does not rewind the backoff', async () => {
    // The other half of the storm's shape: its ten attempts are all ~21 s
    // apart, never spacing out. A growth the ladder had earned and a
    // restart that threw it away is the whole of why.
    const { driver, attempts } = rig(alwaysFails);
    driver.begin();
    await runFor(40_000);
    expect(attempts).toEqual([1000, 3000, 7000, 15_000, 31_000]);

    driver.begin();
    driver.begin();
    await runFor(60_000);
    // Still one every 30 s: where this ladder had climbed to, and where the
    // rungs after a re-reported drop still land.
    expect(attempts.slice(5, 7)).toEqual([61_000, 91_000]);

    driver.stop();
  });

  test('abort() ends the in-flight attempt before a new ladder starts one', async () => {
    // The other arm of the same rule — "wait it out, or end it and wait a
    // moment". A tap on Connect, or a deliberate end followed by a fresh
    // connect, must not race the attempt the ladder is already running:
    // two offers to the same Mac means the loser's peer is the one that
    // gets superseded, and it may be the winner's.
    const seen: (AbortSignal | undefined)[] = [];
    let settle!: (o: 'failed') => void;
    const { driver, attempts } = rig((signal) => {
      seen.push(signal);
      return new Promise<'failed'>((res) => {
        settle = res;
      });
    });
    driver.begin();
    await vi.advanceTimersByTimeAsync(1000);
    expect(attempts).toHaveLength(1);

    let settled = false;
    const aborted = driver.abort().then(() => { settled = true; });
    expect(seen[0]?.aborted).toBe(true); // ended on our terms, at once
    expect(settled).toBe(false);         // …but not yet finished letting go

    settle('failed');
    await aborted;
    expect(settled).toBe(true);

    // And a NEW ladder from here starts a first rung of its own, on an
    // attempt that nothing has aborted.
    driver.begin();
    await runFor(2_000);
    expect(attempts).toHaveLength(2);
    expect(seen[1]?.aborted).toBe(false);

    driver.stop();
  });
});

describe('a rejecting attempt() does not kill the ladder', () => {
  test('a first-attempt network rejection still leads to a second attempt', async () => {
    // The exact live shape: the radio is still down one second after the
    // drop, so `fetch` rejects. Before the `.catch`, this was the end of
    // the ladder — one attempt, then nothing, forever.
    const { driver, attempts } = rig(() => Promise.reject(new TypeError('Failed to fetch')));
    driver.begin();

    await vi.advanceTimersByTimeAsync(1000);
    expect(attempts).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(2000);
    expect(attempts.length).toBeGreaterThan(1);

    driver.stop();
  });

  test('rejections ladder on indefinitely, so a bad radio is survivable', async () => {
    const { driver, calls, attempts } = rig(() => Promise.reject(new Error('offline')));
    driver.begin();
    await runFor(OLD_WINDOW_MS * 3);

    expect(attempts.length).toBeGreaterThan(10);
    expect(calls).toEqual({ refused: 0 });

    driver.stop();
  });

  test('a rejection is failed, never refused — the credential survives', async () => {
    // Load-bearing. `onRefused` is the path that treats the server as having
    // said no, and a refusal clears the stored credential (connect/flow.ts),
    // which can then only be replaced by scanning a fresh QR on the Mac. A
    // moment of bad network must never cost that.
    const { driver, calls } = rig(() => Promise.reject(new TypeError('Failed to fetch')));
    driver.begin();
    await runFor(OLD_WINDOW_MS);

    expect(calls.refused).toBe(0);

    driver.stop();
  });

  test('a rejection then a success still reconnects', async () => {
    let n = 0;
    const { driver, calls, attempts } = rig(() => {
      n += 1;
      return n === 1 ? Promise.reject(new Error('offline')) : Promise.resolve('ok' as const);
    });
    driver.begin();
    await runFor(OLD_WINDOW_MS);

    expect(attempts).toHaveLength(2); // and then it stood down
    expect(calls).toEqual({ refused: 0 });
  });

  test('a real refusal still stops the ladder and reports it', async () => {
    // The server saying no is one of the two things that can end a session
    // — and it is a fact it reported, not a clock we ran out.
    const { driver, calls, attempts } = rig(() => Promise.resolve('refused' as const));
    driver.begin();
    await runFor(OLD_WINDOW_MS);

    expect(attempts).toHaveLength(1);
    expect(calls.refused).toBe(1);
  });
});
