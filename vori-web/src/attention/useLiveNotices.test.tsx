/**
 * `useLiveNotices` must settle. It once re-ran its own effect on its own
 * write (`now` in the deps and set inside), which rendered forever and
 * threw "Maximum update depth exceeded" from the Bell on a fresh load.
 */
import { renderHook } from '@testing-library/react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { useNotices } from '../store/slices';
import { useLiveNotices } from './notices';

describe('useLiveNotices', () => {
  // A real browser's clock moves between renders; a test's often does not,
  // which hides the loop. Make every Date.now() a new millisecond.
  afterEach(() => vi.restoreAllMocks());
  const tickingClock = () => {
    let t = Date.now();
    vi.spyOn(Date, 'now').mockImplementation(() => (t += 1));
  };

  test('renders a bounded number of times with a notice starting later', () => {
    const soon = new Date(Date.now() + 3_600_000).toISOString();
    const later = new Date(Date.now() + 7_200_000).toISOString();
    useNotices.getState().apply({
      items: [{ id: 'a', severity: 'info', title: 'T', body: 'B', starts: soon, ends: later }] as never,
      dismissed: [], checked_at: null,
    }, 1);
    tickingClock();
    let renders = 0;
    const { result } = renderHook(() => { renders += 1; return useLiveNotices(); });
    expect(result.current).toEqual([]);
    expect(renders).toBeLessThan(10);
  });

  test('settles with no notices at all', () => {
    useNotices.getState().apply({ items: [], dismissed: [], checked_at: null }, 2);
    tickingClock();
    let renders = 0;
    renderHook(() => { renders += 1; return useLiveNotices(); });
    expect(renders).toBeLessThan(10);
  });
});
