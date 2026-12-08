/** The full-screen diagram viewer keeps the pad's sun button, and one click
 *  flips the visible theme in both directions. */
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';

const mermaidApi = vi.hoisted(() => ({
  initialize: vi.fn(),
  render: vi.fn(async (_id: string, src: string) => ({ svg: `<svg data-src="${encodeURIComponent(src.trim())}"></svg>` })),
}));
vi.mock('mermaid', () => ({ default: mermaidApi }));

import { renderWithProviders as render } from '../testUtils';
import { useView } from '../store/view';
import { useDiagramStage } from './diagramStage';
import { PadScope } from './padEngage';
import Mermaid from './Mermaid';

beforeEach(() => {
  useView.getState().set({ padLight: false });
  useDiagramStage.setState({ svg: null, title: undefined, owner: null, open: false });
});

async function openFullScreen(withPad = true) {
  const ui = <Mermaid source={'flowchart LR\n  a --> b'} />;
  render(withPad ? <PadScope>{ui}</PadScope> : ui);
  fireEvent.click(await screen.findByRole('button', { name: 'open diagram full screen' }));
  return screen.getByTestId('fullscreen-overlay');
}

describe('full-screen diagram sun button', () => {
  test.each([
    ['dark-iris', 'light-iris', 'light-iris', 'read in a light theme'],
    ['light-iris', 'dark-iris', 'dark-iris', 'read in a dark theme'],
  ] as const)('app %s: present, flips to %s and back', async (theme, flipped, _s, label) => {
    useView.getState().set({ theme });
    const overlay = await openFullScreen();
    expect(overlay.getAttribute('data-theme')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: label }));
    await waitFor(() => expect(screen.getByTestId('fullscreen-overlay').getAttribute('data-theme')).toBe(flipped));
    fireEvent.click(screen.getByRole('button', { name: 'read in the app theme' }));
    await waitFor(() => expect(screen.getByTestId('fullscreen-overlay').getAttribute('data-theme')).toBeNull());
  });

  test('a diagram outside any pad has no sun button', async () => {
    useView.getState().set({ theme: 'dark-iris' });
    await openFullScreen(false);
    expect(screen.queryByRole('button', { name: /read in/ })).toBeNull();
  });
});
