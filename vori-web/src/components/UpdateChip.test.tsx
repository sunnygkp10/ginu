/**
 * The update indication's one rule (§4.2, D6; FR-7; FR-11):
 * `available && latest !== dismissed`, an exact string comparison.
 *
 * The dismissal half is the part worth a test — it is the whole of FR-11
 * and it is one `!==` away from being a "dismiss forever" by accident.
 * The accessibility half is here for the same reason: a chip whose only
 * content is "0.2.0 available" reads as a fragment out of context, and
 * that is exactly the sort of thing that survives review by looking fine.
 */
import { screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, test } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { useUpdates } from '../store/slices';
import { UpdateChip } from './UpdateChip';

const BASE = useUpdates.getState().data;

function slice(patch: Partial<typeof BASE>, version = 1) {
  useUpdates.getState().apply({ ...BASE, ...patch }, version);
}

function draw() {
  return render(<MemoryRouter><UpdateChip /></MemoryRouter>);
}

afterEach(() => {
  useUpdates.getState().apply(BASE, -1);
});

describe('UpdateChip', () => {
  test('silent before any slice has been received', () => {
    draw();
    expect(screen.queryByText(/available/)).toBeNull();
  });

  test('silent when the slice arrives with nothing newer', () => {
    slice({ current: '0.2.0', latest: '0.2.0', available: false });
    draw();
    expect(screen.queryByText(/available/)).toBeNull();
  });

  test('reads "{latest} available" and routes to the settings group', () => {
    slice({ current: '0.1.0', latest: '0.2.0', available: true });
    draw();
    const link = screen.getByRole('link', { name: /0\.2\.0 is available/ });
    expect(link.textContent).toBe('0.2.0 available');
    expect(link.getAttribute('href')).toBe('/settings/updates');
  });

  test('a link, so it is in the tab order without a tabindex of its own', () => {
    slice({ current: '0.1.0', latest: '0.2.0', available: true });
    draw();
    const link = screen.getByRole('link', { name: /0\.2\.0 is available/ });
    expect(link.tagName).toBe('A');
    expect(link.getAttribute('tabindex')).toBeNull();
  });

  test('dismissing THIS version hides it', () => {
    slice({ current: '0.1.0', latest: '0.2.0', available: true, dismissed: '0.2.0' });
    draw();
    expect(screen.queryByText(/available/)).toBeNull();
  });

  test('…and the next version raises it again — no clearing step', () => {
    slice({ current: '0.1.0', latest: '0.2.1', available: true, dismissed: '0.2.0' });
    draw();
    expect(screen.getByRole('link', { name: /0\.2\.1 is available/ })).toBeTruthy();
  });

  test('a dismissal for a version that was never offered hides nothing', () => {
    slice({ current: '0.1.0', latest: '0.2.0', available: true, dismissed: '9.9.9' });
    draw();
    expect(screen.getByRole('link', { name: /0\.2\.0 is available/ })).toBeTruthy();
  });

  test('never announced: no live region, no alert, no status role', () => {
    slice({ current: '0.1.0', latest: '0.2.0', available: true });
    const { container } = draw();
    expect(container.querySelector('[aria-live]')).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.queryByRole('status')).toBeNull();
  });
});
