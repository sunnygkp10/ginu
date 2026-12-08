/**
 * freeze-reconnect.md C1 — the `reconnecting` display state. Pins the
 * done-condition directly: glyph, word, colour, flat plinth, and that the
 * proof-of-life blink never fires for it (a frozen face must not blink).
 */
import { render, screen } from '@testing-library/react';
import { act } from 'react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { Face, faceGlyph, Plinth, STATE_WORD, stateColorVar } from './Face';

afterEach(() => {
  vi.useRealTimers();
});

describe('reconnecting: the state table', () => {
  test('glyph is the small-eyes face, not broken and not paused', () => {
    expect(faceGlyph('reconnecting')).toBe('·‿·');
  });

  test('word is RECONNECTING', () => {
    expect(STATE_WORD.reconnecting).toBe('RECONNECTING');
  });

  test('colour is the muted var', () => {
    expect(stateColorVar('reconnecting')).toBe('var(--muted)');
  });
});

describe('reconnecting: Face', () => {
  test('renders the glyph in the muted colour', () => {
    render(<Face activity="reconnecting" />);
    const el = screen.getByLabelText('Ginu is reconnecting');
    expect(el).toHaveTextContent('·‿·');
    expect(el.style.color).toBe('var(--muted)');
  });

  test('never blinks — the frozen face holds steady', () => {
    vi.useFakeTimers();
    render(<Face activity="reconnecting" />);
    act(() => {
      vi.advanceTimersByTime(10_000);
    });
    // the blink glyph is '−‿−'; if the interval ran despite the exclusion
    // it would appear here for 140ms windows
    expect(screen.getByLabelText('Ginu is reconnecting')).toHaveTextContent('·‿·');
  });
});

describe('reconnecting: Plinth', () => {
  test('bars are flat and at --line, like muted', () => {
    const { container } = render(<Plinth activity="reconnecting" />);
    const bars = container.querySelectorAll('span > span');
    expect(bars.length).toBeGreaterThan(0);
    bars.forEach((bar) => {
      expect((bar as HTMLElement).style.background).toBe('var(--line)');
    });
  });
});
