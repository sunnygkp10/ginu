/**
 * The buffer and the native bridge, in isolation — `rtc.ts` owns the actual
 * sampling and is exercised through its own integration paths. What has to
 * stay true here: samples never dedup (each is a fresh reading even when
 * every field repeats), lifecycle transitions dedup on repeat exactly like
 * `postmortem.ts`'s state transitions, a drain is continuous rather than
 * connection-scoped, the cap holds, and the native bridge only accepts the
 * transitions it actually knows about.
 */
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { drainAudiotel, getNativeSession, recordAudiotelSample, recordLifecycle, setAudiotelPushListener } from './audiotel';

const sample = {
  ctxState: 'running' as AudioContextState,
  elMuted: false,
  elPaused: false,
  elVolume: 1,
  elReadyState: 4,
  elHasSrc: true,
  sinkId: null,
  visibility: 'visible' as DocumentVisibilityState,
  micLive: true,
  trackReadyState: 'live' as MediaStreamTrackState,
  trackMuted: false,
  trackEnabled: true,
  packetsReceived: 100,
  bytesReceived: 20000,
  concealedSamples: 0,
  totalSamplesReceived: 48000,
  audioLevel: 0.4,
  nativeCategory: null,
  nativeMode: null,
  nativeRoute: null,
};

beforeEach(() => {
  drainAudiotel(); // leftovers from a prior test must not leak in
  setAudiotelPushListener(null);
  vi.useFakeTimers();
  vi.setSystemTime(0);
});

describe('audio samples', () => {
  test('every sample is kept, even identical ones back to back', () => {
    recordAudiotelSample(sample);
    recordAudiotelSample(sample);
    const events = drainAudiotel();
    expect(events).toHaveLength(2);
    expect(events[0]).toEqual({ kind: 'audiotel', ms: 0, ...sample });
  });
});

describe('lifecycle transitions', () => {
  test('a repeated transition is not recorded twice', () => {
    recordLifecycle('page_hidden');
    recordLifecycle('page_hidden');
    recordLifecycle('page_visible');
    const events = drainAudiotel();
    expect(events).toEqual([
      { kind: 'lifecycle', ms: 0, transition: 'page_hidden' },
      { kind: 'lifecycle', ms: 0, transition: 'page_visible' },
    ]);
  });
});

describe('the buffer', () => {
  test('a drain hands over everything and leaves the buffer empty', () => {
    recordLifecycle('page_hidden');
    expect(drainAudiotel()).toHaveLength(1);
    expect(drainAudiotel()).toHaveLength(0);
  });

  test('a stuck send path cannot flood the log past the cap', () => {
    for (let i = 0; i < 200; i += 1) recordAudiotelSample(sample);
    const events = drainAudiotel();
    expect(events.length).toBeLessThanOrEqual(120);
    expect(events).toHaveLength(120);
  });

  test('every push notifies the registered listener, not just the tick', () => {
    let calls = 0;
    setAudiotelPushListener(() => {
      calls += 1;
    });
    recordAudiotelSample(sample);
    recordLifecycle('page_hidden');
    expect(calls).toBe(2);
  });
});

describe('the native bridge', () => {
  test('installs window.__voriAudiotel', () => {
    expect(window.__voriAudiotel).toBeDefined();
  });

  test('reportLifecycle only accepts known native transitions', () => {
    window.__voriAudiotel!.reportLifecycle('native_screen_locked');
    window.__voriAudiotel!.reportLifecycle('made_up_transition');
    const events = drainAudiotel();
    expect(events).toEqual([{ kind: 'lifecycle', ms: 0, transition: 'native_screen_locked' }]);
  });

  test('reportNativeSession is readable back via getNativeSession', () => {
    expect(getNativeSession()).toBeNull();
    window.__voriAudiotel!.reportNativeSession({ category: 'playAndRecord', mode: 'videoChat', route: 'Speaker' });
    expect(getNativeSession()).toEqual({ category: 'playAndRecord', mode: 'videoChat', route: 'Speaker' });
  });
});
