import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';

const acts = vi.fn(() => 'rid-1');
vi.mock('../connection/connection', () => ({ connection: { act: (...a: unknown[]) => (acts as (...x: unknown[]) => string)(...a) } }));

import { useSession } from '../store/slices';
import { playerFixtures } from './playerFixtures';
import { sendPlayer, usePlayer } from './usePlayer';

const setData = (data: Record<string, unknown>) =>
  act(() => { useSession.setState({ data: data as never }); });

beforeEach(() => { acts.mockClear(); });

describe('usePlayer', () => {
  test('null when the key is absent (an older backend)', () => {
    setData({});
    expect(renderHook(() => usePlayer()).result.current).toBeNull();
  });

  test('null for the empty slice the server holds before a recording loads', () => {
    setData({ player: {} });
    expect(renderHook(() => usePlayer()).result.current).toBeNull();
  });

  test.each(Object.keys(playerFixtures) as Array<keyof typeof playerFixtures>)('returns the %s slice', (state) => {
    setData({ player: playerFixtures[state] });
    expect(renderHook(() => usePlayer()).result.current).toEqual(playerFixtures[state]);
  });

  test('follows a change in the store', () => {
    setData({ player: playerFixtures.playing });
    const { result } = renderHook(() => usePlayer());
    expect(result.current?.state).toBe('playing');
    setData({ player: playerFixtures.paused });
    expect(result.current?.state).toBe('paused');
  });
});

describe('sendPlayer', () => {
  test('posts one page.player act with the command only', () => {
    expect(sendPlayer('pause')).toBe('rid-1');
    expect(acts).toHaveBeenCalledTimes(1);
    expect(acts).toHaveBeenCalledWith('page.player', { cmd: 'pause' }, undefined);
  });

  test('seek carries t, and the recording id when given', () => {
    sendPlayer('seek', 30, 'pg-0123abcd');
    expect(acts).toHaveBeenCalledWith('page.player', { cmd: 'seek', t: 30, id: 'pg-0123abcd' }, undefined);
  });

  test('t of 0 is sent, not dropped', () => {
    sendPlayer('seek', 0);
    expect(acts).toHaveBeenCalledWith('page.player', { cmd: 'seek', t: 0 }, undefined);
  });
});
