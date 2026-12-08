/**
 * The renderer owns every colour: a theme switch redraws a live diagram with
 * the new palette, and what the source says about colour is never passed on.
 */
import { act, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';

const mermaidApi = vi.hoisted(() => ({
  initialize: vi.fn(),
  render: vi.fn(async (_id: string, src: string) => ({ svg: `<svg data-src="${encodeURIComponent(src)}"></svg>` })),
}));
vi.mock('mermaid', () => ({ default: mermaidApi }));

import { renderWithProviders as render } from '../testUtils';
import { useView } from '../store/view';
import Mermaid from './Mermaid';
import { FullScreenOverlay } from './FullScreenOverlay';
import { PadThemeContext } from './padEngage';

beforeEach(() => {
  mermaidApi.initialize.mockClear();
  mermaidApi.render.mockClear();
  useView.getState().set({ theme: 'dark-iris' });
});

describe('Mermaid theming', () => {
  test('a theme switch redraws the diagram with that theme', async () => {
    render(<Mermaid source="flowchart LR\n A-->B" />);
    await waitFor(() => expect(mermaidApi.render).toHaveBeenCalledTimes(1));
    expect(mermaidApi.initialize.mock.calls.at(-1)![0].themeVariables.darkMode).toBe(true);

    act(() => useView.getState().set({ theme: 'light-iris' }));
    await waitFor(() => expect(mermaidApi.render).toHaveBeenCalledTimes(2));
    expect(mermaidApi.initialize.mock.calls.at(-1)![0].themeVariables.darkMode).toBe(false);
  });

  test('the source cannot reconfigure the theme', async () => {
    render(<Mermaid source={"%%{init: {'theme':'dark'}}%%\nflowchart LR\n style A fill:black\n A-->B"} />);
    await waitFor(() => expect(mermaidApi.render).toHaveBeenCalled());
    const sent = mermaidApi.render.mock.calls[0][1];
    expect(sent).not.toMatch(/init|fill/);
    expect(mermaidApi.initialize.mock.calls[0][0].secure).toEqual(expect.arrayContaining(['theme', 'themeVariables']));
  });
});

describe('full screen', () => {
  test('inherits the pad theme scope through the portal', () => {
    render(
      <PadThemeContext.Provider value="light-iris">
        <FullScreenOverlay title="t" onClose={() => {}}><span>body</span></FullScreenOverlay>
      </PadThemeContext.Provider>,
    );
    expect(screen.getByText('body').closest('[data-theme]')?.getAttribute('data-theme')).toBe('light-iris');
  });

  test('without a pad scope it sets no scope of its own, so the app theme shows through', () => {
    render(<FullScreenOverlay title="t" onClose={() => {}}><span>body</span></FullScreenOverlay>);
    expect(screen.getByText('body').closest('[data-theme]')).toBe(document.documentElement);
  });
});
