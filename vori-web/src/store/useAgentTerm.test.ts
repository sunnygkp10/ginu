/**
 * `useAgentTerm` against a mocked `agent.tail`: the loader states, the
 * old-backend fallback, "load earlier", retry, and a reconnect's gap fill.
 */
import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';

const query = vi.fn();
vi.mock('../connection/connection', async (orig) => ({
  ...(await orig<typeof import('../connection/connection')>()),
  connection: { query: (...a: unknown[]) => query(...a) },
}));

import { termOnFrame, termReset, useTermStore } from './agentTerm';
import { useLive } from './live';
import { useAgentTerm } from './useAgentTerm';
import { useWiredStore } from './wired';

const reply = (over = {}) => ({
  run: 'r1', seq: 3, lines: ['a', 'b', 'c'], truncated: false, record: {}, ...over,
});

function served(on = true) {
  useWiredStore.setState({
    ready: true, slices: new Set(), queries: on ? new Set(['agent.tail']) : new Set(),
  });
}

beforeEach(() => {
  query.mockReset();
  termReset();
  useLive.setState({ conn: 'live', tails: {} });
  served();
});

describe('useAgentTerm', () => {
  test('a first open shows the loader, then the snapshot lines', async () => {
    let resolve!: (v: unknown) => void;
    query.mockReturnValue(new Promise((r) => { resolve = r; }));
    const { result } = renderHook(() => useAgentTerm('t1', 'focus', ['seed']));
    await waitFor(() => expect(query).toHaveBeenCalled());
    expect(query).toHaveBeenCalledWith('agent.tail', { label: 't1', max_bytes: 32768 });
    expect(result.current.loading).toBe(true);
    expect(result.current.lines).toEqual([]);
    await act(async () => resolve(reply()));
    expect(result.current.loading).toBe(false);
    expect(result.current.lines).toEqual(['a', 'b', 'c']);
  });

  test('stream frames after the snapshot extend it; the mount registers interest', async () => {
    query.mockResolvedValue(reply());
    const { result, unmount } = renderHook(() => useAgentTerm('t1', 'prefetch'));
    await waitFor(() => expect(result.current.lines).toHaveLength(3));
    expect(useTermStore.getState().interest).toEqual({ t1: 'prefetch' });
    act(() => termOnFrame('t1', { line: 'd', run: 'r1', seq: 4 }));
    expect(result.current.lines).toEqual(['a', 'b', 'c', 'd']);
    unmount();
    expect(useTermStore.getState().interest).toEqual({});
    expect(useTermStore.getState().entries.t1.lines).toHaveLength(4);   // kept after leaving
  });

  test('re-opening within the run asks for a gap fill, showing held lines with the thin loader', async () => {
    query.mockResolvedValueOnce(reply());
    const first = renderHook(() => useAgentTerm('t1'));
    await waitFor(() => expect(first.result.current.lines).toHaveLength(3));
    first.unmount();
    let resolve!: (v: unknown) => void;
    query.mockReturnValueOnce(new Promise((r) => { resolve = r; }));
    const { result } = renderHook(() => useAgentTerm('t1'));
    await waitFor(() => expect(query).toHaveBeenCalledTimes(2));
    expect(query.mock.calls[1][1]).toEqual({ label: 't1', max_bytes: 32768, since: 3, run: 'r1' });
    expect(result.current.updating).toBe(true);
    expect(result.current.loading).toBe(false);
    expect(result.current.lines).toEqual(['a', 'b', 'c']);
    await act(async () => resolve(reply({ seq: 4, lines: ['d'] })));
    expect(result.current.lines).toEqual(['a', 'b', 'c', 'd']);
    expect(result.current.updating).toBe(false);
  });

  test('a dropped link and its return fill what was missed', async () => {
    query.mockResolvedValueOnce(reply());
    const { result } = renderHook(() => useAgentTerm('t1'));
    await waitFor(() => expect(result.current.lines).toHaveLength(3));
    act(() => useLive.setState({ conn: 'reconnecting' }));
    query.mockResolvedValueOnce(reply({ seq: 5, lines: ['d', 'e'] }));
    act(() => useLive.setState({ conn: 'live' }));
    await waitFor(() => expect(result.current.lines).toHaveLength(5));
    expect(query.mock.calls[1][1]).toMatchObject({ since: 3, run: 'r1' });
  });

  test('a truncated snapshot offers earlier lines, and loading them replaces with a bigger one', async () => {
    query.mockResolvedValueOnce(reply({ truncated: true }));
    const { result } = renderHook(() => useAgentTerm('t1'));
    await waitFor(() => expect(result.current.truncated).toBe(true));
    query.mockResolvedValueOnce(reply({ lines: ['x', 'y', 'a', 'b', 'c'], truncated: false }));
    act(() => result.current.loadEarlier());
    await waitFor(() => expect(result.current.lines).toHaveLength(5));
    expect(query.mock.calls[1][1]).toEqual({ label: 't1', max_bytes: 131072 });
    expect(result.current.truncated).toBe(false);
  });

  test('a failed fetch says so and Retry asks again', async () => {
    query.mockRejectedValueOnce(new Error('boom'));
    const { result } = renderHook(() => useAgentTerm('t1', 'focus', ['seed']));
    await waitFor(() => expect(result.current.error).not.toBeNull());
    expect(result.current.loading).toBe(false);
    expect(result.current.lines).toEqual(['seed']);       // the record's own tail, not a blank
    query.mockResolvedValueOnce(reply());
    act(() => result.current.refresh());
    await waitFor(() => expect(result.current.lines).toEqual(['a', 'b', 'c']));
    expect(result.current.error).toBeNull();
  });

  test('a backend without agent.tail: the seed plus the stream, no query, no loader', async () => {
    served(false);
    useLive.setState({ tails: { t1: ['live1'] } });
    const { result } = renderHook(() => useAgentTerm('t1', 'focus', ['seed']));
    expect(result.current.fallback).toBe(true);
    expect(result.current.loading).toBe(false);
    expect(result.current.lines).toEqual(['seed', 'live1']);   // seed kept as it was when streaming began (A3)
    expect(query).not.toHaveBeenCalled();
  });
});
