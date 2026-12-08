/**
 * Auto-close is for content vori put up that the user may forget about. The moment
 * the user engages deliberately (full screen, zoom, scroll) the render is pinned —
 * including a countdown that is already running.
 */
import { act, fireEvent, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { useSettings } from '../store/slices';
import type { ImageComponent } from 'vori-types';

vi.mock('../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));

const { Scratchpad } = await import('./Scratchpad');

const grid: ImageComponent = {
  type: 'image', layout: 'grid',
  images: [
    { id: 'a'.repeat(32), w: 400, h: 300, caption: 'one' },
    { id: 'b'.repeat(32), w: 300, h: 400, caption: 'two' },
  ],
};

const IDLE_S = 10;
const COUNTDOWN_S = 5;

let onClose: ReturnType<typeof vi.fn<() => void>>;

beforeEach(() => {
  vi.useFakeTimers();
  const s = useSettings.getState();
  s.apply({
    ...s.data,
    scratchpad: { autoclose: true, idle_floor_s: IDLE_S, idle_per_chars: 400,
                  idle_per_chars_s: 0, idle_ceiling_s: IDLE_S, countdown_s: COUNTDOWN_S },
  } as never, s.version + 1);
  onClose = vi.fn<() => void>();
  render(<Scratchpad occupant={{ kind: 'component', obj: grid } as never} onClose={onClose} />);
});

afterEach(() => { vi.useRealTimers(); });

const advance = (s: number) => act(() => { vi.advanceTimersByTime(s * 1000); });

describe('scratchpad auto-close pinning', () => {
  test('untouched content still counts down and closes', () => {
    advance(IDLE_S + 1);
    expect(screen.getByText(/closing in/)).toBeInTheDocument();
    advance(COUNTDOWN_S + 1);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  test('opening an image full screen cancels the pending timer', () => {
    advance(IDLE_S - 2);
    fireEvent.click(screen.getByRole('button', { name: 'open one full screen' }));
    advance(IDLE_S + COUNTDOWN_S + 30);
    expect(screen.queryByText(/closing in/)).not.toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
  });

  test('opening an image full screen cancels a countdown already running', () => {
    advance(IDLE_S + 1);
    expect(screen.getByText(/closing in/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'open one full screen' }));
    advance(1); // the banner fades out before it unmounts
    expect(screen.queryByText(/closing in/)).not.toBeInTheDocument();
    advance(COUNTDOWN_S + 30);
    expect(onClose).not.toHaveBeenCalled();
  });

  test('closing the viewer does not un-pin the render', () => {
    fireEvent.click(screen.getByRole('button', { name: 'open one full screen' }));
    fireEvent.click(screen.getByRole('button', { name: 'close image' }));
    advance(IDLE_S + COUNTDOWN_S + 30);
    expect(onClose).not.toHaveBeenCalled();
  });

  test('zooming the pad cancels it, running countdown included', () => {
    advance(IDLE_S + 1);
    expect(screen.getByText(/closing in/)).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole('button', { name: 'zoom in' })[0]);
    advance(1); // the banner fades out before it unmounts
    expect(screen.queryByText(/closing in/)).not.toBeInTheDocument();
    advance(IDLE_S + COUNTDOWN_S + 30);
    expect(onClose).not.toHaveBeenCalled();
  });

  test('scrolling the pad cancels it', () => {
    advance(IDLE_S - 2);
    const scroller = document.querySelector('.overflow-y-auto') as HTMLElement;
    fireEvent.scroll(scroller);
    advance(IDLE_S + COUNTDOWN_S + 30);
    expect(onClose).not.toHaveBeenCalled();
  });
});
