/** htmlpad 2.6: the playout clock, against a fake level feed and fake stats. */
import { afterEach, describe, expect, test } from 'vitest';
import {
  createJitterEstimator, createPlayoutClock, DEFAULT_OUTPUT_LATENCY_S, MAX_EXTRAPOLATE_S,
  playoutClock, sentenceKey, wirePlayoutClock,
} from './playoutClock';
import { useConversation } from '../store/slices';
import { useLive } from '../store/live';

function fakeTime(start = 1000) {
  let t = start;
  return { now: () => t, advance: (ms: number) => { t += ms; } };
}

describe('desk: the last level sample plus the time since it arrived', () => {
  test('interpolates between frames at rate 1', () => {
    const time = fakeTime();
    const c = createPlayoutClock(time.now);
    c.setSentence(1);
    expect(c.position(1)).toBeNull();               // no sample yet
    c.feed(0.5);
    expect(c.position(1)).toBeCloseTo(0.5);
    time.advance(40);
    expect(c.position(1)).toBeCloseTo(0.54);
    c.feed(0.583);                                   // the next frame
    expect(c.position(1)).toBeCloseTo(0.583);
  });

  test('never runs backwards within a sentence', () => {
    const time = fakeTime();
    const c = createPlayoutClock(time.now);
    c.setSentence(3);
    c.feed(1.0);
    time.advance(80);
    expect(c.position(3)).toBeCloseTo(1.08);
    c.feed(1.06);                                    // a late frame, slightly behind
    expect(c.position(3)).toBeCloseTo(1.08);
  });

  test('a replay of the same sentence starts it over', () => {
    const time = fakeTime();
    const c = createPlayoutClock(time.now);
    c.setSentence(4);
    c.feed(2.0);
    expect(c.position(4)).toBeCloseTo(2.0);
    c.feed(0.1);
    expect(c.position(4)).toBeCloseTo(0.1);
  });

  test('stops counting a little past its last sample', () => {
    const time = fakeTime();
    const c = createPlayoutClock(time.now);
    c.setSentence(1);
    c.feed(0.2);
    time.advance(5000);
    expect(c.position(1)).toBeCloseTo(0.2 + MAX_EXTRAPOLATE_S);
  });

  test('answers only for the sentence playing, and resets on a new one', () => {
    const time = fakeTime();
    const c = createPlayoutClock(time.now);
    c.setSentence(1);
    c.feed(0.9);
    expect(c.position(2)).toBeNull();
    c.setSentence(2);
    expect(c.position(1)).toBeNull();
    expect(c.position(2)).toBeNull();              // no sample for it yet
    c.feed(0.05);
    expect(c.position(2)).toBeCloseTo(0.05);
  });

  test('not speaking is no position', () => {
    const c = createPlayoutClock(fakeTime().now);
    c.setSentence(1);
    c.feed(0.3);
    c.feed(null);
    expect(c.position(1)).toBeNull();
  });
});

describe('phone: the same estimate minus J', () => {
  test('J is subtracted, so the start of a sentence is not yet heard', () => {
    const time = fakeTime();
    const c = createPlayoutClock(time.now);
    c.setLag(0.12);
    c.setSentence(9);
    c.feed(0.05);
    expect(c.position(9)).toBeCloseTo(-0.07);
    time.advance(100);
    expect(c.position(9)).toBeCloseTo(0.03);
    c.setLag(0);
    expect(c.lag()).toBe(0);
  });

  test('a bad lag is no lag', () => {
    const c = createPlayoutClock(fakeTime().now);
    c.setLag(Number.NaN);
    expect(c.lag()).toBe(0);
    c.setLag(-1);
    expect(c.lag()).toBe(0);
  });

  test('J: jitter-buffer delay per emitted sample, averaged over five, plus output', () => {
    const j = createJitterEstimator();
    // before two samples: the output allowance alone
    expect(j.sample({ jitterBufferDelay: 0, jitterBufferEmittedCount: 0 })).toBe(DEFAULT_OUTPUT_LATENCY_S);
    // 48 000 samples a second, each held 60 ms on average this interval
    let delay = 0;
    let count = 0;
    const tick = (per: number) => {
      count += 48_000;
      delay += 48_000 * per;
      return j.sample({ jitterBufferDelay: delay, jitterBufferEmittedCount: count }, 0.01);
    };
    expect(tick(0.06)).toBeCloseTo(0.07);
    for (let i = 0; i < 4; i++) tick(0.06);
    // five intervals of 60 ms; a sixth at 160 ms pushes the oldest out
    expect(tick(0.16)).toBeCloseTo((0.06 * 4 + 0.16) / 5 + 0.01);
  });

  test('J ignores a counter that went backwards or did not move', () => {
    const j = createJitterEstimator();
    j.sample({ jitterBufferDelay: 10, jitterBufferEmittedCount: 1000 });
    expect(j.sample({ jitterBufferDelay: 10, jitterBufferEmittedCount: 1000 })).toBe(DEFAULT_OUTPUT_LATENCY_S);
    expect(j.sample({ jitterBufferDelay: 5, jitterBufferEmittedCount: 500 })).toBe(DEFAULT_OUTPUT_LATENCY_S);
    expect(j.sample({})).toBe(DEFAULT_OUTPUT_LATENCY_S);
  });
});

describe('wired to the live stores', () => {
  type Settable = { setState: (p: Record<string, unknown>) => void };
  afterEach(() => {
    (useConversation as unknown as Settable).setState({ version: -1 });
    useLive.setState({ level: null });
  });

  test('speaking.n names the sentence and each level frame feeds it', () => {
    wirePlayoutClock();
    (useConversation as unknown as Settable).setState({
      version: 1,
      data: { ...useConversation.getState().data, speaking: { text: 'One two.', n: 41 } },
    });
    useLive.setState({ level: { activity: 'speaking', in: 0, out: 0.2, spoken: 0.3 } });
    expect(playoutClock.position(41)).toBeCloseTo(0.3, 1);
    useLive.setState({ level: { activity: 'listening', in: 0, out: 0 } });
    expect(playoutClock.position(41)).toBeNull();
  });

  test('an old server without n keys the sentence by its text', () => {
    expect(sentenceKey({ text: 'Hi.', n: 2 })).toBe(2);
    expect(sentenceKey({ text: 'Hi.' })).toBe('Hi.');
    expect(sentenceKey({})).toBeNull();
    expect(sentenceKey(undefined)).toBeNull();
  });
});
