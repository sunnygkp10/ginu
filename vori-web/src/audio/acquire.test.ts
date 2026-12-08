/**
 * The window gate (browser-audio, task `offscreen`).
 *
 * What these assert is the wiring the rig cannot: that the acquisition the
 * gate *can* help is inside it, that the window always ends up hidden
 * whatever the call did, and — the one that would otherwise rot — that
 * later acquisitions deliberately leave the window alone.
 * That last one is a measured decision, not an optimisation. The rig
 * (/`) shows that only the first `show()` of a
 * window's life flips the page to `visible`, and that a later `show()`
 * fires no `visibilitychange` at all — so repeating the manoeuvre would put
 * a sliver of blank window on the user's screen and change nothing. If
 * somebody later makes re-acquisition work by minting a fresh window, these
 * tests are where that change has to be argued.
 *
 * The gate keeps module-level state (a spent flag, a shown flag and a
 * serialising promise chain), so every test re-imports the module fresh
 * rather than inheriting the previous one's.
 */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';

type Acquire = typeof import('./acquire');

interface WindowCall {
  op: 'show' | 'hide' | 'setPosition' | 'outerPosition';
  x?: number;
  y?: number;
}

/** A stand-in for `__TAURI__.window`, recording the order of every window
 * operation — order is the whole point here, not counts. */
function fakeTauri(opts: { relocatedTo?: { x: number; y: number }; failShow?: boolean; failHide?: boolean } = {}) {
  const calls: WindowCall[] = [];
  let position = { x: -5000, y: -5000 };
  const win = {
    label: 'audio',
    show: vi.fn(async () => {
      calls.push({ op: 'show' });
      if (opts.failShow) throw new Error('window.show not allowed on window "audio"');
      if (opts.relocatedTo) position = opts.relocatedTo;
    }),
    hide: vi.fn(async () => {
      calls.push({ op: 'hide' });
      if (opts.failHide) throw new Error('window.hide not allowed on window "audio"');
    }),
    setPosition: vi.fn(async (p: { x: number; y: number }) => {
      calls.push({ op: 'setPosition', x: p.x, y: p.y });
      position = { x: p.x, y: p.y };
    }),
    outerPosition: vi.fn(async () => {
      calls.push({ op: 'outerPosition' });
      return position;
    }),
  };
  class PhysicalPosition {
    constructor(
      public x: number,
      public y: number,
    ) {}
  }
  (window as unknown as { __TAURI__?: unknown }).__TAURI__ = {
    window: { getCurrentWindow: () => win, PhysicalPosition },
  };
  return { calls, win };
}

/** `getUserMedia` that records whether the window was shown at the instant
 * it was called — the exact condition WebKit turned out to be checking. */
function fakeGetUserMedia(
  calls: WindowCall[],
  behaviour: (c: MediaStreamConstraints) => Promise<MediaStream> = async () => ({}) as MediaStream,
) {
  const shownAtCall: boolean[] = [];
  const gum = vi.fn(async (c: MediaStreamConstraints) => {
    const shown = calls.some((op) => op.op === 'show') && calls[calls.length - 1]?.op !== 'hide';
    shownAtCall.push(shown);
    return behaviour(c);
  });
  vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: gum } });
  return { gum, shownAtCall };
}

let acquire: Acquire;

beforeEach(async () => {
  vi.resetModules();
  acquire = await import('./acquire');
});

afterEach(() => {
  delete (window as unknown as { __TAURI__?: unknown }).__TAURI__;
  vi.unstubAllGlobals();
});

describe('inside the Tauri audio window', () => {
  test('the window is shown off-screen for the call and hidden after it', async () => {
    const { calls } = fakeTauri();
    const { shownAtCall } = fakeGetUserMedia(calls);

    await acquire.acquireForPosture('earphones');

    expect(shownAtCall).toEqual([true]);
    expect(calls.map((c) => c.op)).toEqual(['setPosition', 'show', 'outerPosition', 'hide']);
    // Parked off-screen *before* the show, never after it — a show that
    // preceded the move is a blank window on someone's desktop.
    expect(calls[0]).toEqual({ op: 'setPosition', x: -5000, y: -5000 });
  });

  test('later acquisitions do not touch the window', async () => {
    const { calls } = fakeTauri();
    const { gum } = fakeGetUserMedia(calls);

    await acquire.acquireForPosture('earphones');
    const afterFirst = calls.length;
    await acquire.acquireForPosture('speakers');
    await acquire.acquireForPosture('earphones');

    // Measured, not assumed: a second show fires no visibilitychange, so
    // the acquisition is issued regardless and the window is left alone
    // rather than flashed at the user for nothing.
    expect(gum).toHaveBeenCalledTimes(3);
    expect(calls).toHaveLength(afterFirst);
    expect(calls.filter((c) => c.op === 'show')).toHaveLength(1);
    expect(calls.filter((c) => c.op === 'hide')).toHaveLength(1);
  });

  test('the constraint fallback chain shares one show, and never retries hidden', async () => {
    const { calls } = fakeTauri();
    let attempt = 0;
    const { gum, shownAtCall } = fakeGetUserMedia(calls, async () => {
      attempt += 1;
      if (attempt === 1) throw new DOMException('no', 'OverconstrainedError');
      return {} as MediaStream;
    });

    const got = await acquire.acquireForPosture('speakers');

    expect(gum).toHaveBeenCalledTimes(2);
    expect(shownAtCall).toEqual([true, true]);
    expect(calls.filter((c) => c.op === 'show')).toHaveLength(1);
    expect(got.constraints).toBe(acquire.SPEAKER_CONSTRAINTS_FALLBACK);
  });

  test('a rejected acquisition still hides the window', async () => {
    const { calls } = fakeTauri();
    fakeGetUserMedia(calls, async () => {
      throw new DOMException('denied', 'NotAllowedError');
    });

    await expect(acquire.acquireForPosture('earphones')).rejects.toThrow('denied');
    expect(calls[calls.length - 1]?.op).toBe('hide');
  });

  test('overlapping acquisitions show once and hide once', async () => {
    const { calls } = fakeTauri();
    let release!: () => void;
    const held = new Promise<void>((r) => {
      release = r;
    });
    // Held by posture, not by call order: the gate lets the second
    // acquisition straight through, so it is the one that runs first.
    fakeGetUserMedia(calls, async (c) => {
      if ((c.audio as MediaTrackConstraints).echoCancellation === false) await held;
      return {} as MediaStream;
    });

    const a = acquire.acquireForPosture('earphones');
    const b = acquire.acquireForPosture('speakers');
    // The second acquisition finishes while the first is still pending. It
    // must not hide the window out from under the first one's call, and it
    // must not show a second time either.
    await b;
    expect(calls.filter((c) => c.op === 'hide')).toHaveLength(0);
    release();
    await a;

    expect(calls.filter((c) => c.op === 'show')).toHaveLength(1);
    expect(calls.filter((c) => c.op === 'hide')).toHaveLength(1);
    expect(calls[calls.length - 1]?.op).toBe('hide');
  });

  test('an acquisition that never settles still gets the window hidden', async () => {
    vi.useFakeTimers();
    try {
      const { calls } = fakeTauri();
      fakeGetUserMedia(calls, () => new Promise<MediaStream>(() => {}));

      const warnings: string[] = [];
      void acquire.acquireForPosture('earphones', (m) => warnings.push(m));
      // Let the show's promise chain drain, then run out the watchdog.
      await vi.advanceTimersByTimeAsync(0);
      expect(calls.filter((c) => c.op === 'hide')).toHaveLength(0);
      await vi.advanceTimersByTimeAsync(60_000);

      // Without this the `finally` never runs and the window sits on the
      // user's screen for the life of the session — the one failure the
      // gate is not allowed to have.
      expect(calls.filter((c) => c.op === 'hide')).toHaveLength(1);
      expect(warnings.join(' ')).toContain('has not answered');
    } finally {
      vi.useRealTimers();
    }
  });

  test('a window macOS relocated onto a display is parked again', async () => {
    const { calls } = fakeTauri({ relocatedTo: { x: 0, y: 0 } });
    fakeGetUserMedia(calls);
    const warnings: string[] = [];

    await acquire.acquireForPosture('earphones', (m) => warnings.push(m));

    expect(calls.map((c) => c.op)).toEqual([
      'setPosition', 'show', 'outerPosition', 'setPosition', 'hide',
    ]);
    expect(warnings.join(' ')).toContain('relocated');
  });

  test('a show that the capability layer refuses warns but still acquires', async () => {
    const { calls } = fakeTauri({ failShow: true });
    const { gum } = fakeGetUserMedia(calls);
    const warnings: string[] = [];

    await acquire.acquireForPosture('earphones', (m) => warnings.push(m));

    // Degrading to today's behaviour beats refusing: outside this one
    // window there is nothing to show and capture works fine.
    expect(gum).toHaveBeenCalledTimes(1);
    expect(warnings.join(' ')).toContain('could not show');
  });

  test('a hide that fails warns and does not break the next acquisition', async () => {
    const { calls } = fakeTauri({ failHide: true });
    const { gum } = fakeGetUserMedia(calls);
    const warnings: string[] = [];

    await acquire.acquireForPosture('earphones', (m) => warnings.push(m));
    await acquire.acquireForPosture('earphones', (m) => warnings.push(m));

    expect(gum).toHaveBeenCalledTimes(2);
    expect(calls.filter((c) => c.op === 'show')).toHaveLength(1);
    expect(warnings.filter((w) => w.includes('could not hide'))).toHaveLength(1);
  });
});

describe('outside Tauri (the plain-browser developer door)', () => {
  test('acquires with no window manoeuvre at all', async () => {
    const calls: WindowCall[] = [];
    const { gum } = fakeGetUserMedia(calls);

    const got = await acquire.acquireForPosture('earphones');

    expect(gum).toHaveBeenCalledWith({ audio: acquire.EARPHONE_CONSTRAINTS });
    expect(got.constraints).toBe(acquire.EARPHONE_CONSTRAINTS);
    expect(calls).toEqual([]);
  });
});
