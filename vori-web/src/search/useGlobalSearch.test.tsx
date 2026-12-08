import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { connection } from '../connection/connection';
import { queryClient } from '../connection/query';
import { useLive } from '../store/live';
import { useWiredStore } from '../store/wired';
import { useDebounced, useGlobalSearch } from './useGlobalSearch';

vi.mock('../connection/connection', async (orig) => ({
  ...(await orig<typeof import('../connection/connection')>()),
  connection: { query: vi.fn() },
}));

const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
const query = connection.query as unknown as ReturnType<typeof vi.fn>;

const group = (n: number) => ({ groups: [{ scope: 'memory', total: n, truncated: false, hits: [] }] });
function hello(queries: string[] | undefined) {
  act(() => useWiredStore.getState().setFromHello({}, undefined, undefined, undefined, queries));
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  queryClient.clear();
  query.mockReset();
  useLive.setState({ conn: 'live' } as never);
  useWiredStore.setState({ ready: false, slices: new Set(), acts: null, streams: new Set(), queries: null, server: null });
});
afterEach(() => { vi.useRealTimers(); });

describe('useDebounced', () => {
  test('holds the old value until the new one has been still for the delay', () => {
    const { result, rerender } = renderHook(({ v }) => useDebounced(v, 200), { initialProps: { v: 'a' } });
    rerender({ v: 'ab' });
    expect(result.current).toBe('a');
    act(() => { vi.advanceTimersByTime(199); });
    expect(result.current).toBe('a');
    act(() => { vi.advanceTimersByTime(2); });
    expect(result.current).toBe('ab');
  });
});

describe('useGlobalSearch', () => {
  test('a server without search.global gets no request, and says so', () => {
    hello(['memory.tree']);
    const { result } = renderHook(() => useGlobalSearch('billing'), { wrapper });
    act(() => { vi.advanceTimersByTime(500); });
    expect(query).not.toHaveBeenCalled();
    expect(result.current).toMatchObject({ served: false, oldServer: true, groups: [], pending: false });
  });

  test('before any hello it is neither served nor accused of being old', () => {
    const { result } = renderHook(() => useGlobalSearch('billing'), { wrapper });
    expect(result.current).toMatchObject({ served: false, oldServer: false });
    expect(query).not.toHaveBeenCalled();
  });

  test('one character asks nothing; two ask once after the debounce', async () => {
    hello(['search.global']);
    query.mockResolvedValue(group(3));
    const { result, rerender } = renderHook(({ t }) => useGlobalSearch(t), { wrapper, initialProps: { t: 'b' } });
    act(() => { vi.advanceTimersByTime(500); });
    expect(query).not.toHaveBeenCalled();
    rerender({ t: 'bi' });
    expect(result.current.pending).toBe(true);
    expect(query).not.toHaveBeenCalled();
    act(() => { vi.advanceTimersByTime(250); });
    await waitFor(() => expect(result.current.groups[0]?.total).toBe(3));
    expect(query).toHaveBeenCalledTimes(1);
    expect(query).toHaveBeenCalledWith('search.global', { text: 'bi' });
    expect(result.current.pending).toBe(false);
  });

  test('a stale answer for earlier text is never shown', async () => {
    hello(['search.global']);
    const pending: Record<string, (v: unknown) => void> = {};
    query.mockImplementation((_n: string, p: { text: string }) => new Promise((res) => { pending[p.text] = res; }));
    const { result, rerender } = renderHook(({ t }) => useGlobalSearch(t), { wrapper, initialProps: { t: 'bil' } });
    act(() => { vi.advanceTimersByTime(250); });
    await waitFor(() => expect(pending.bil).toBeTruthy());
    rerender({ t: 'bill' });
    act(() => { vi.advanceTimersByTime(250); });
    await waitFor(() => expect(pending.bill).toBeTruthy());
    await act(async () => { pending.bill(group(1)); });
    await waitFor(() => expect(result.current.groups[0]?.total).toBe(1));
    await act(async () => { pending.bil(group(99)); });
    expect(result.current.groups[0]?.total).toBe(1);
  });

  test('scopes ride the request, and a whole-request failure is reported, not thrown', async () => {
    hello(['search.global']);
    query.mockRejectedValue(new Error('socket closed'));
    const { result } = renderHook(() => useGlobalSearch('billing', ['memory']), { wrapper });
    act(() => { vi.advanceTimersByTime(250); });
    await waitFor(() => expect(query).toHaveBeenCalledWith('search.global', { text: 'billing', scopes: ['memory'] }));
    await waitFor(() => expect(result.current.error).toBe('socket closed'), { timeout: 2000 });
    expect(result.current.groups).toEqual([]);
  });

  test('a reconnect asks again instead of replaying the old answer', async () => {
    hello(['search.global']);
    query.mockResolvedValueOnce(group(1)).mockResolvedValueOnce(group(2));
    const { result } = renderHook(() => useGlobalSearch('billing'), { wrapper });
    act(() => { vi.advanceTimersByTime(250); });
    await waitFor(() => expect(result.current.groups[0]?.total).toBe(1));
    act(() => useLive.setState({ conn: 'down' } as never));
    act(() => useLive.setState({ conn: 'live' } as never));
    await waitFor(() => expect(result.current.groups[0]?.total).toBe(2));
    expect(query).toHaveBeenCalledTimes(2);
  });
});
