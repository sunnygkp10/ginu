import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { act, fireEvent, screen } from '@testing-library/react';
import { renderWithProviders as render } from '../testUtils';
import { ActionToast } from './Toasts';

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

test('action toasts do not extend their lifetime on parent renders', () => {
  const message = { text: 'Artifact removed', label: 'Undo', run: vi.fn() };
  const first = vi.fn(), latest = vi.fn();
  const { rerender } = render(<ActionToast message={message} onDismiss={first} />);
  act(() => vi.advanceTimersByTime(3000));
  rerender(<ActionToast message={message} onDismiss={latest} />);
  act(() => vi.advanceTimersByTime(3000));
  expect(first).not.toHaveBeenCalled();
  expect(latest).toHaveBeenCalledTimes(1);
});

test('undo invokes its action at most once, even before the parent removes it', () => {
  const run = vi.fn(), dismiss = vi.fn();
  render(<ActionToast message={{ text: 'Artifact removed', label: 'Undo', run }} onDismiss={dismiss} />);
  fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
  fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
  expect(run).toHaveBeenCalledTimes(1);
  expect(dismiss).toHaveBeenCalledTimes(1);
});
