import { renderHook } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import { useDisplayActivity } from './useDisplayActivity';
import { useLive } from '../store/live';
import { useSession } from '../store/slices';

vi.mock('../store/live');
vi.mock('../store/slices');

/**
 * Both stores are selector hooks — `useLive(s => s.conn)` — so a stub has
 * to APPLY the selector, not hand one back. `mockReturnValue(fn)` made the
 * hook return the selector itself, which is a function and equals nothing
 * these tests assert.
 */
function stubStores(conn: string, activity: string): void {
  vi.mocked(useLive).mockImplementation(
    ((selector: (s: unknown) => unknown) => selector({ conn })) as never,
  );
  vi.mocked(useSession).mockImplementation(
    ((selector: (s: unknown) => unknown) => selector({ data: { activity } })) as never,
  );
}

describe('useDisplayActivity', () => {
  it('returns the session activity when conn is live', () => {
    stubStores('live', 'speaking');

    const { result } = renderHook(() => useDisplayActivity());
    expect(result.current).toBe('speaking');
  });

  it('returns reconnecting when conn is reconnecting', () => {
    stubStores('reconnecting', 'speaking');

    const { result } = renderHook(() => useDisplayActivity());
    expect(result.current).toBe('reconnecting');
  });

  it('returns the session activity for other conn states', () => {
    stubStores('syncing', 'thinking');

    const { result } = renderHook(() => useDisplayActivity());
    expect(result.current).toBe('thinking');
  });
});
