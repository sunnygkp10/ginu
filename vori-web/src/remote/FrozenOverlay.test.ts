/**
 * The one line on the frozen picture that says a retry is happening
 * (the `icestorm` task's third item).
 * What was wrong without it: the overlay's elapsed counter was the only
 * moving thing, and the phone showed it
 * climbing through ten consecutive failed attempts — `retryDelayMs`'s ladder
 * firing a fresh offer every ~21 s, none of them reaching `connected`. Time
 * passing and work being done looked identical. This is the smallest thing
 * that tells them apart, and it is asserted here rather than through a
 * render because the component has no DOM in this project's suite
 * (reconnect.test.ts's fake `document` is the same trade).
 *
 * Stated as a person would: "is it still trying, and how long until it
 * tries again?"
 */
import { describe, expect, test } from 'vitest';
import { canRetryNow, retryText } from './FrozenOverlay';

const NOW = 1_700_000_000_000;

describe('what the held picture says about the retry', () => {
  test('nothing to say, nothing drawn', () => {
    // No ladder at all — the ordinary frozen render before one starts.
    expect(retryText(null, NOW)).toBeNull();
    // A ladder that has stood down: `stop()` reports the count it reached
    // with nothing pending, which is the state the exit fade runs in.
    expect(retryText({ attempt: 3, inFlight: false, retryAt: null }, NOW)).toBeNull();
  });

  test('an attempt in the air says so, and counts from one', () => {
    // `attempt` is what has FAILED, so the attempt now running is one more.
    // The first attempt of a drop reads "attempt 1", not "attempt 0".
    expect(retryText({ attempt: 0, inFlight: true, retryAt: null }, NOW))
      .toBe('attempt 1 — trying now');
    expect(retryText({ attempt: 4, inFlight: true, retryAt: null }, NOW))
      .toBe('attempt 5 — trying now');
  });

  test('a wait counts down, and never says zero while it is still waiting', () => {
    // At the top of the first rung: `retryAt` is a wall clock, so this is
    // the countdown a person watches.
    expect(retryText({ attempt: 0, inFlight: false, retryAt: NOW + 1000 }, NOW))
      .toBe('attempt 1 in 1s');
    expect(retryText({ attempt: 2, inFlight: false, retryAt: NOW + 30_000 }, NOW))
      .toBe('attempt 3 in 30s');

    // The last moments of a wait. `ceil` is the whole reason this is not
    // "in 0s": a rung with 400 ms left is still a rung being waited out, and
    // "in 0s" reads as a retry that has already happened.
    expect(retryText({ attempt: 0, inFlight: false, retryAt: NOW + 400 }, NOW))
      .toBe('attempt 1 in 1s');
    // And a clock that has slipped past the moment (a suspended tab, an iOS
    // timer that fired late) clamps rather than counting into the negative.
    expect(retryText({ attempt: 0, inFlight: false, retryAt: NOW - 5_000 }, NOW))
      .toBe('attempt 1 in 0s');
  });
});

describe('when the held picture offers a way to stop waiting', () => {
  // The button is offered against a WAIT, never against work
  // already happening: the driver's `retryNow()` is a deliberate no-op
  // while an attempt is in flight, and a control that did nothing on a
  // screen where everything else is inert is the precise impression this
  // overlay was built to prevent.

  test('a rung being waited out is the one case it is offered', () => {
    expect(canRetryNow({ attempt: 0, inFlight: false, retryAt: NOW + 1000 })).toBe(true);
    // The case it is FOR: the backoff at its 30s cap, with a person who
    // already knows the network came back.
    expect(canRetryNow({ attempt: 6, inFlight: false, retryAt: NOW + 30_000 })).toBe(true);
    // Still offered past the moment the rung was due — a late timer on a
    // suspended tab is exactly when hurrying it along is worth something.
    expect(canRetryNow({ attempt: 2, inFlight: false, retryAt: NOW - 5_000 })).toBe(true);
  });

  test('never while an attempt is already running', () => {
    expect(canRetryNow({ attempt: 0, inFlight: true, retryAt: null })).toBe(false);
    expect(canRetryNow({ attempt: 9, inFlight: true, retryAt: null })).toBe(false);
  });

  test('never when there is no rung pending at all', () => {
    // No ladder: the ordinary frozen render before one starts.
    expect(canRetryNow(null)).toBe(false);
    // Parked behind a hidden page, or stood down — both report no
    // `retryAt`, and the driver refuses the tap in both.
    expect(canRetryNow({ attempt: 3, inFlight: false, retryAt: null })).toBe(false);
  });

  test('it is offered exactly when the retry line has a countdown to collapse', () => {
    // The button sits under that line and acts on it, so the two must not
    // be able to disagree: a countdown with no button is a wait the user cannot
    // shorten, and a button with no countdown is one that does nothing.
    const states = [
      { attempt: 0, inFlight: false, retryAt: NOW + 1000 },
      { attempt: 4, inFlight: false, retryAt: NOW + 30_000 },
      { attempt: 0, inFlight: true, retryAt: null },
      { attempt: 3, inFlight: false, retryAt: null },
    ];
    for (const s of states) {
      const line = retryText(s, NOW);
      const counting = line !== null && line.includes(' in ');
      expect(canRetryNow(s)).toBe(counting);
    }
  });
});
