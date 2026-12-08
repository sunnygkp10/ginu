import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { useSession } from '../store/slices';

const nudgeChime = vi.fn();
const setMuteBy = vi.fn();
vi.mock('./chime', () => ({
  nudgeChime: () => nudgeChime(),
  setMuteBy: (by: string | undefined) => setMuteBy(by),
}));

import { useMuteSounds } from './muteSounds';

const set = (fields: Record<string, unknown>) =>
  act(() => {
    useSession.setState((s) => ({ data: { ...s.data, ...fields } }));
  });

beforeEach(() => {
  nudgeChime.mockClear();
  setMuteBy.mockClear();
  useSession.setState((s) => ({ data: { ...s.data, mute_by: '', muted_speech_nudge: undefined } }));
});

describe('useMuteSounds', () => {
  test('the count as it stands on connect is history, never replayed', () => {
    set({ mute_by: 'auto', muted_speech_nudge: 3 });
    renderHook(() => useMuteSounds());
    expect(nudgeChime).not.toHaveBeenCalled();
  });

  test('a bump after that plays the nudge once', () => {
    set({ mute_by: 'auto', muted_speech_nudge: 3 });
    renderHook(() => useMuteSounds());
    set({ muted_speech_nudge: 4 });
    expect(nudgeChime).toHaveBeenCalledTimes(1);
    set({ mute_by: 'auto' });
    expect(nudgeChime).toHaveBeenCalledTimes(1);
  });

  test('who muted the user reaches the chimes as it changes', () => {
    renderHook(() => useMuteSounds());
    set({ mute_by: 'user' });
    expect(setMuteBy).toHaveBeenLastCalledWith('user');
    set({ mute_by: '' });
    expect(setMuteBy).toHaveBeenLastCalledWith('');
  });
});
