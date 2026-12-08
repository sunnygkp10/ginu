import { act, fireEvent, render, renderHook, screen } from '@testing-library/react';
import { beforeEach, describe, expect, test } from 'vitest';
import { useLive } from '../store/live';
import { useConversation, useSession } from '../store/slices';
import { CAPTIONS_KEY, Captions, CaptionsToggle, useCaptionsPref } from './Captions';
import { playerFixtures } from './playerFixtures';

const TEXT = 'The token refreshes before it expires.';
const CUES = [[0.2, 3], [0.5, 9], [0.9, 15]];

const setup = (player: unknown, spoken: number | null = null) => act(() => {
  useSession.setState({ data: { player } as never });
  useConversation.setState({ data: { ...useConversation.getState().data, speaking: { text: TEXT, cues: CUES } } });
  useLive.setState({ level: spoken == null ? null : ({ activity: 'speaking', spoken } as never) });
});
const lit = () => screen.queryByTestId('caption-lit')?.textContent;

beforeEach(() => { window.localStorage.clear(); });

describe('Captions', () => {
  test('shows the fixture sentence and the highlight advances with level.spoken', () => {
    setup(playerFixtures.playing, 0.6);
    render(<Captions />);
    expect(screen.getByTestId('caption-line').textContent).toBe(TEXT);
    expect(lit()).toBe(TEXT.slice(0, 9));
    act(() => { useLive.setState({ level: { activity: 'speaking', spoken: 1 } as never }); });
    expect(lit()).toBe(TEXT.slice(0, 15));
  });

  test('empty while Ginu answers live (player interrupted), paused or idle', () => {
    for (const s of ['interrupted', 'paused', 'idle', 'ended'] as const) {
      setup(playerFixtures[s], 0.6);
      const { unmount } = render(<Captions />);
      expect(screen.queryByTestId('caption-line')).toBeNull();
      unmount();
    }
  });

  test('off when the toggle is off', () => {
    setup(playerFixtures.playing, 0.6);
    render(<Captions enabled={false} />);
    expect(screen.queryByTestId('caption-line')).toBeNull();
  });
});

describe('the per-device toggle', () => {
  test('defaults on, and the choice is remembered', () => {
    const { result, unmount } = renderHook(() => useCaptionsPref());
    expect(result.current[0]).toBe(true);
    act(() => result.current[1](false));
    expect(window.localStorage.getItem(CAPTIONS_KEY)).toBe('off');
    unmount();
    expect(renderHook(() => useCaptionsPref()).result.current[0]).toBe(false);
  });

  test('the button flips it', () => {
    let v = true;
    render(<CaptionsToggle on={v} onChange={(x) => { v = x; }} />);
    fireEvent.click(screen.getByRole('button', { name: 'Captions' }));
    expect(v).toBe(false);
  });
});
