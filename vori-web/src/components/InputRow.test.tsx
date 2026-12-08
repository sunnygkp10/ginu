/** The bottom block is compact: the controls sit directly on the disclaimer,
 *  which is the smallest type role in a muted colour. (Pixel gaps are
 *  measured in the live page; this pins the structure that produces them.) */
import { screen } from '@testing-library/react';
import { expect, test } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { useWiredStore } from '../store/wired';
import { InputRow } from './InputRow';

test('no gap between the controls row and the disclaimer; disclaimer is text-label and quiet', () => {
  useWiredStore.setState({ ready: true, slices: new Set(), acts: new Set(['attach', 'mic_mute']) });
  render(<InputRow />);
  const p = screen.getByText(/Ginu uses AI/);
  const row = p.parentElement!;
  expect(row.className).not.toMatch(/\bgap-/);
  expect(p.className).toContain('text-label');
  expect(p.className).toContain('text-fg-faint');
  expect(p.className).not.toMatch(/\b(p|py|pt|pb|my|mt|mb)-/);
  expect(screen.getByLabelText('attach a file')).toBeTruthy();
});
