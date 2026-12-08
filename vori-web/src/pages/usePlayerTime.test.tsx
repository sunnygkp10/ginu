import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { useLive } from '../store/live';
import { useSession } from '../store/slices';
import { playerFixtures } from './playerFixtures';
import { TimeInterp, usePlayerTime } from './usePlayerTime';

describe('TimeInterp', () => {
  test('advances smoothly between samples and never runs backwards in a sentence', () => {
    const t = new TimeInterp();
    t.sample(4, 42, 0, 0);
    const seen: number[] = [];
    for (let ms = 0; ms <= 400; ms += 50) seen.push(t.value(ms));
    // a late, low sample (the feed lags the frame clock) must not pull it back
    t.sample(4, 42, 0.1, 400);
    seen.push(t.value(420));
    t.sample(4, 42, 0.5, 450);
    seen.push(t.value(460));
    for (let k = 1; k < seen.length; k++) expect(seen[k]).toBeGreaterThanOrEqual(seen[k - 1]);
    expect(seen[0]).toBe(42);
    expect(seen[8]).toBeCloseTo(42.4, 5);
  });

  test('on a sentence change it jumps to the new t0', () => {
    const t = new TimeInterp();
    t.sample(4, 42, 0, 0);
    expect(t.value(3000)).toBeCloseTo(45, 5);
    t.sample(5, 44.5, 0, 3000);          // the next sentence started earlier than the guess
    expect(t.value(3000)).toBe(44.5);
  });

  test('clamps to the limit', () => {
    const t = new TimeInterp();
    t.sample(4, 42, 0, 0);
    expect(t.value(10_000, 46)).toBe(46);
    expect(t.value(20_000, 46)).toBe(46);
  });

  test('re-bases on a new spoken sample', () => {
    const t = new TimeInterp();
    t.sample(4, 42, 0, 0);
    t.sample(4, 42, 2, 1000);
    expect(t.value(1000)).toBeCloseTo(44, 5);
  });
});

describe('usePlayerTime', () => {
  beforeEach(() => { vi.useFakeTimers({ toFake: ['requestAnimationFrame', 'cancelAnimationFrame', 'performance'] }); });
  afterEach(() => vi.useRealTimers());
  const set = (slot: unknown) => act(() => { useSession.setState({ data: { player: slot } as never }); });

  test('null with nothing loaded; the exact t when not playing', () => {
    set({});
    expect(renderHook(() => usePlayerTime()).result.current).toBeNull();
    set(playerFixtures.paused);
    expect(renderHook(() => usePlayerTime()).result.current).toBe(45.25);
  });

  test('while playing it follows level.spoken and advances by frame', () => {
    set(playerFixtures.playing);        // i=4, t0=42
    act(() => { useLive.setState({ level: { activity: 'speaking', spoken: 1 } as never }); });
    const { result } = renderHook(() => usePlayerTime());
    expect(result.current).toBeCloseTo(43, 1);
    act(() => { vi.advanceTimersByTime(500); });
    expect(result.current!).toBeGreaterThan(43.3);
    const before = result.current!;
    act(() => { useLive.setState({ level: { activity: 'speaking', spoken: 0.2 } as never }); });
    act(() => { vi.advanceTimersByTime(50); });
    expect(result.current!).toBeGreaterThanOrEqual(before);   // never backwards
  });
});
