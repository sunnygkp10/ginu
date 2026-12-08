import { fireEvent, render, screen } from '@testing-library/react';
import { expect, test } from 'vitest';
import { Presence } from './Presence';

test('keeps the same surface for exit, makes it inert, and removes it when the transition ends', () => {
  const { rerender } = render(<Presence><section aria-label="Details">Content</section></Presence>);
  const surface = screen.getByRole('region');
  rerender(<Presence>{false}</Presence>);
  expect(surface).toBeInTheDocument();
  expect(surface).toHaveAttribute('inert');
  expect(surface).toHaveAttribute('aria-hidden', 'true');
  expect(surface).toHaveClass('vori-fade-exit');
  fireEvent.transitionEnd(surface);
  expect(surface).not.toBeInTheDocument();
});

test('reopening during exit reuses the surface and restores interaction', () => {
  const { rerender } = render(<Presence><section aria-label="Details">First</section></Presence>);
  const surface = screen.getByRole('region');
  rerender(<Presence>{null}</Presence>);
  rerender(<Presence><section aria-label="Details">Second</section></Presence>);
  expect(screen.getByRole('region')).toBe(surface);
  expect(surface).not.toHaveAttribute('inert');
  expect(surface).not.toHaveAttribute('aria-hidden');
  expect(surface).toHaveTextContent('Second');
  expect(surface).toHaveClass('vori-fade-entered');
});
