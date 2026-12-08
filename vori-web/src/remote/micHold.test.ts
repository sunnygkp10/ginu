/**
 * The microphone's owner (freeze-reconnect §4.1, task A1).
 *
 * Every assertion here is about a thing a person in a car can observe: is
 * the microphone still this app's, or has the radio got it. Nothing asserts
 * an internal flag — the only questions asked are "was the device opened",
 * "is it the same microphone", and "was it stopped". `getUserMedia` is
 * stubbed as one small object with the fields these functions touch, the way
 * `rtc.test.ts` stubs `navigator.wakeLock`; no real browser runs this suite.
 */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import * as micHold from './micHold';

interface FakeTrack {
  kind: string;
  readyState: MediaStreamTrackState;
  stop: ReturnType<typeof vi.fn>;
}

function fakeTrack(kind = 'audio'): FakeTrack {
  const t: FakeTrack = {
    kind,
    readyState: 'live',
    stop: vi.fn(() => {
      t.readyState = 'ended';
    }),
  };
  return t;
}

/** What iOS does when a phone call takes the recording route: the track
 *  ends where it stands, and nobody in this app called `stop()`. */
function endedByTheSystem(t: FakeTrack): void {
  t.readyState = 'ended';
}

function fakeStream(tracks: FakeTrack[]): MediaStream {
  return {
    getTracks: () => tracks,
    getAudioTracks: () => tracks.filter((t) => t.kind === 'audio'),
  } as unknown as MediaStream;
}

/** Installs a `getUserMedia` that hands out a fresh track per call and
 *  returns the spy plus the tracks it produced, in order. */
function stubMic(): { gum: ReturnType<typeof vi.fn>; handedOut: FakeTrack[] } {
  const handedOut: FakeTrack[] = [];
  const gum = vi.fn(async () => {
    const t = fakeTrack();
    handedOut.push(t);
    return fakeStream([t]);
  });
  vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: gum } });
  return { gum, handedOut };
}

beforeEach(() => {
  vi.spyOn(console, 'log').mockImplementation(() => {});
});

afterEach(() => {
  micHold.release();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('holding one microphone', () => {
  test('the first ensure() opens the device and hands back a live track', async () => {
    const { gum } = stubMic();

    const t = await micHold.ensure();

    expect(gum).toHaveBeenCalledTimes(1);
    expect(t?.readyState).toBe('live');
    expect(micHold.track()).toBe(t);
  });

  test('asking again gets the SAME microphone — the device is opened once', async () => {
    const { gum } = stubMic();

    const first = await micHold.ensure();
    const second = await micHold.ensure();

    expect(second).toBe(first);
    expect(gum).toHaveBeenCalledTimes(1);
  });

  test('two askers racing — a gate mount and a ladder attempt — open it once', async () => {
    const { gum } = stubMic();

    const [a, b] = await Promise.all([micHold.ensure(), micHold.ensure()]);

    expect(a).toBe(b);
    expect(gum).toHaveBeenCalledTimes(1);
  });

  test('a run of ensure()s never stops the microphone — this is the defect', async () => {
    const { handedOut } = stubMic();

    const t = await micHold.ensure();
    await micHold.ensure();
    await micHold.ensure();

    expect(handedOut[0]!.stop).not.toHaveBeenCalled();
    expect(t?.readyState).toBe('live');
  });
});

describe('a microphone taken away by the system', () => {
  test('a track that ended is not handed out as if it were held', async () => {
    stubMic();

    const first = await micHold.ensure();
    endedByTheSystem(first as unknown as FakeTrack);

    expect(micHold.track()).toBeNull();
  });

  test('the next ensure() acquires a fresh one — how an iOS call comes back', async () => {
    const { gum, handedOut } = stubMic();

    const first = await micHold.ensure();
    endedByTheSystem(first as unknown as FakeTrack);
    const second = await micHold.ensure();

    expect(gum).toHaveBeenCalledTimes(2);
    expect(second).not.toBe(first);
    expect(second?.readyState).toBe('live');
    // And nothing in this app stopped the dead one; the system ended it.
    expect(handedOut[0]!.stop).not.toHaveBeenCalled();
  });
});

describe('release() is the only way the microphone is given back', () => {
  test('it stops the track and leaves nothing held', async () => {
    stubMic();
    const t = await micHold.ensure();

    micHold.release();

    expect(t?.readyState).toBe('ended');
    expect(micHold.track()).toBeNull();
  });

  test('it stops every track the device handed over, not just the one in use', async () => {
    const audio = fakeTrack();
    const spare = fakeTrack('audio');
    const gum = vi.fn(async () => fakeStream([audio, spare]));
    vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: gum } });

    await micHold.ensure();
    micHold.release();

    expect(audio.stop).toHaveBeenCalledTimes(1);
    expect(spare.stop).toHaveBeenCalledTimes(1);
  });

  test('a session can take the microphone back afterwards', async () => {
    const { gum } = stubMic();

    const first = await micHold.ensure();
    micHold.release();
    const second = await micHold.ensure();

    expect(gum).toHaveBeenCalledTimes(2);
    expect(second).not.toBe(first);
    expect(second?.readyState).toBe('live');
  });

  test('releasing with nothing held is harmless', () => {
    stubMic();
    expect(() => micHold.release()).not.toThrow();
  });

  test('releasing mid-acquisition leaves no microphone open behind it', async () => {
    let handOver: (s: MediaStream) => void = () => {};
    const arriving = fakeTrack();
    const gum = vi.fn(
      () =>
        new Promise<MediaStream>((resolve) => {
          handOver = resolve;
        }),
    );
    vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: gum } });

    const pending = micHold.ensure();
    micHold.release(); // the user ended the session while the prompt was still up
    handOver(fakeStream([arriving]));

    expect(await pending).toBeNull();
    expect(arriving.stop).toHaveBeenCalledTimes(1);
    expect(micHold.track()).toBeNull();
  });
});

describe('no microphone available', () => {
  test('a refusal is a null, not a throw — the ladder must survive it', async () => {
    const gum = vi.fn(async () => {
      throw new DOMException('denied', 'NotAllowedError');
    });
    vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: gum } });

    await expect(micHold.ensure()).resolves.toBeNull();
    expect(micHold.track()).toBeNull();
  });

  test('the next attempt asks again — a mic taken is a reason to retry', async () => {
    let refuse = true;
    const granted = fakeTrack();
    const gum = vi.fn(async () => {
      if (refuse) throw new DOMException('denied', 'NotAllowedError');
      return fakeStream([granted]);
    });
    vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: gum } });

    expect(await micHold.ensure()).toBeNull();
    refuse = false;
    const t = await micHold.ensure();

    expect(gum).toHaveBeenCalledTimes(2);
    expect(t?.readyState).toBe('live');
  });
});

/**
 * The platform split (§4.3, F1). A phone holds the microphone for as long as
 * the freeze lasts, because iOS hands it to whatever app asks next and
 * nothing is ever stuck. A desktop tab lets go after ninety seconds, because
 * macOS shares input devices and NOTHING will ever reclaim it — hold forever
 * there and the recording indicator stays lit for hours over a session that
 * may never come back.
 *
 * The verdict is taken once per page load, so each case loads the module
 * fresh rather than asking the same one twice.
 */
describe('who gives the microphone back after a long freeze', () => {
  /** A platform, as the three signals the proxy is allowed to read. */
  async function verdictFor(platform: {
    matchMedia?: unknown;
    pointerFine?: boolean;
    maxTouchPoints?: unknown;
    mobile?: boolean;
  }): Promise<boolean> {
    vi.resetModules();
    const matchMedia = 'matchMedia' in platform
      ? platform.matchMedia
      : (q: string) => ({ matches: q === '(pointer: fine)' && platform.pointerFine === true });
    vi.stubGlobal('window', { matchMedia });
    vi.stubGlobal('navigator', {
      maxTouchPoints: platform.maxTouchPoints,
      ...(platform.mobile === undefined ? {} : { userAgentData: { mobile: platform.mobile } }),
    });
    const fresh = await import('./micHold');
    return fresh.releasesOnLongFreeze();
  }

  test('a Mac tab: a fine pointer, no touch, and Chrome saying not-mobile', async () => {
    expect(await verdictFor({ pointerFine: true, maxTouchPoints: 0, mobile: false })).toBe(true);
  });

  test('a Mac tab in Safari, which has no userAgentData at all', async () => {
    // Absent is not a veto — requiring it would mean only Chrome ever
    // released, which is not a platform distinction, it is a browser one.
    expect(await verdictFor({ pointerFine: true, maxTouchPoints: 0 })).toBe(true);
  });

  test('a phone: no fine pointer — it holds, whatever else is true', async () => {
    expect(await verdictFor({ pointerFine: false, maxTouchPoints: 5, mobile: true })).toBe(false);
  });

  test('an iPad claiming to be a Mac: fine pointer, but it has fingers', async () => {
    expect(await verdictFor({ pointerFine: true, maxTouchPoints: 5, mobile: false })).toBe(false);
  });

  test('a fine pointer that also says mobile is believed about being mobile', async () => {
    expect(await verdictFor({ pointerFine: true, maxTouchPoints: 0, mobile: true })).toBe(false);
  });

  // The rule the other cases are decorations on: anything we cannot read is
  // answered with HOLDING. A lit indicator on a Mac is a smaller harm than
  // a phone in a car losing the microphone mid-sentence, so every gap in
  // the evidence falls that way.
  test('ambiguous holds: no matchMedia at all', async () => {
    expect(await verdictFor({ matchMedia: undefined, maxTouchPoints: 0 })).toBe(false);
  });

  test('ambiguous holds: a matchMedia that throws', async () => {
    expect(await verdictFor({
      matchMedia: () => { throw new Error('unsupported query'); },
      maxTouchPoints: 0,
    })).toBe(false);
  });

  test('ambiguous holds: maxTouchPoints is not a number', async () => {
    expect(await verdictFor({ pointerFine: true, maxTouchPoints: undefined, mobile: false }))
      .toBe(false);
  });

  test('the decision is taken once and reported once', async () => {
    vi.resetModules();
    vi.stubGlobal('window', { matchMedia: () => ({ matches: true }) });
    vi.stubGlobal('navigator', { maxTouchPoints: 0 });
    const log = vi.spyOn(console, 'log').mockImplementation(() => {});
    const fresh = await import('./micHold');

    expect(fresh.releasesOnLongFreeze()).toBe(true);
    expect(fresh.releasesOnLongFreeze()).toBe(true);
    expect(fresh.releasesOnLongFreeze()).toBe(true);

    expect(log).toHaveBeenCalledTimes(1);
  });

  test('ninety seconds, comfortably past the Mac\'s own twenty-second revert', async () => {
    expect(micHold.DESKTOP_MIC_HOLD_MS).toBe(90_000);
  });
});

describe('why the microphone was not given', () => {
  afterEach(() => {
    micHold.release();
    vi.unstubAllGlobals();
  });

  function rejectWith(name: string) {
    const err = Object.assign(new Error(name), { name });
    vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: vi.fn(async () => { throw err; }) } });
    vi.stubGlobal('isSecureContext', true);
  }

  test('NotAllowedError is refused', async () => {
    rejectWith('NotAllowedError');
    expect(await micHold.ensure()).toBeNull();
    expect(micHold.failure()).toBe('refused');
  });

  test('NotReadableError is busy', async () => {
    rejectWith('NotReadableError');
    expect(await micHold.ensure()).toBeNull();
    expect(micHold.failure()).toBe('busy');
  });

  test('no mediaDevices is unavailable, and nothing is asked', async () => {
    vi.stubGlobal('navigator', {});
    expect(await micHold.ensure()).toBeNull();
    expect(micHold.failure()).toBe('unavailable');
  });

  test('an insecure page is unavailable even with the API present', async () => {
    const gum = vi.fn();
    vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: gum } });
    vi.stubGlobal('isSecureContext', false);
    expect(await micHold.ensure()).toBeNull();
    expect(micHold.failure()).toBe('unavailable');
    expect(gum).not.toHaveBeenCalled();
  });

  test('a success clears the reason', async () => {
    rejectWith('NotAllowedError');
    await micHold.ensure();
    stubMic();
    expect(await micHold.ensure()).not.toBeNull();
    expect(micHold.failure()).toBeNull();
  });
});
