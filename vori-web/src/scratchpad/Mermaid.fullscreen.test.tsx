/**
 * Opening a diagram full screen: every diagram opens ITSELF, in a markdown
 * push as much as standalone, by click, Enter or double-click; the card says
 * so; and a light/dark toggle redraws a fence in place rather than remounting
 * it (a remount left a window where the stage was empty and the gesture was
 * silently dropped).
 */
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';

const mermaidApi = vi.hoisted(() => ({
  initialize: vi.fn(),
  render: vi.fn(async (_id: string, src: string) => ({ svg: `<svg data-src="${encodeURIComponent(src.trim())}"></svg>` })),
}));
vi.mock('mermaid', () => ({ default: mermaidApi }));

import { renderWithProviders as render } from '../testUtils';
import { useView } from '../store/view';
import { openNearestDiagram, useDiagramStage } from './diagramStage';
import { PadThemeContext } from './padEngage';
import Mermaid from './Mermaid';
import MarkdownView from './MarkdownView';

const FENCES = ['flowchart LR\n  a --> one', 'flowchart LR\n  a --> two', 'flowchart LR\n  a --> three']
  .map((f) => '```mermaid\n' + f + '\n```').join('\n\ntext between\n\n');

const cards = () => screen.getAllByRole('button', { name: 'open diagram full screen' });
const overlaySrc = () => {
  const svg = within(screen.getByTestId('fullscreen-overlay')).getByTestId('fs-svg').querySelector('svg')!;
  return decodeURIComponent(svg.getAttribute('data-src')!);
};

beforeEach(() => {
  mermaidApi.initialize.mockClear();
  mermaidApi.render.mockClear();
  useView.getState().set({ theme: 'dark-iris', padLight: false });
  useDiagramStage.setState({ svg: null, title: undefined, owner: null, open: false });
});

async function drawnFences() {
  render(<MarkdownView text={FENCES} reading />);
  await waitFor(() => expect(cards()).toHaveLength(3));
  return cards();
}

describe('a markdown push with several diagrams', () => {
  test('double-click opens THAT fence, not whichever drew last', async () => {
    const c = await drawnFences();
    fireEvent.doubleClick(c[0]);
    expect(overlaySrc()).toContain('one');
  });

  test('so does the middle one, and a click or Enter', async () => {
    const c = await drawnFences();
    fireEvent.click(c[1]);
    expect(overlaySrc()).toContain('two');
    fireEvent.click(screen.getByRole('button', { name: 'close full screen' }));
    expect(screen.queryByTestId('fullscreen-overlay')).toBeNull();
    fireEvent.keyDown(c[2], { key: 'Enter' });
    expect(overlaySrc()).toContain('three');
  });

  test('closing returns to the page', async () => {
    const c = await drawnFences();
    fireEvent.doubleClick(c[0]);
    fireEvent.click(screen.getByRole('button', { name: 'close full screen' }));
    expect(screen.queryByTestId('fullscreen-overlay')).toBeNull();
  });
});

describe('the header button', () => {
  test('opens the diagram nearest the middle of the screen, not the last one drawn', async () => {
    const c = await drawnFences();
    const at = (top: number, bottom: number) => ({ top, bottom }) as DOMRect;
    const mid = window.innerHeight / 2;
    c[0].getBoundingClientRect = () => at(mid - 1500, mid - 1100); // scrolled past
    c[1].getBoundingClientRect = () => at(mid - 200, mid + 200);   // on screen
    c[2].getBoundingClientRect = () => at(mid + 900, mid + 1300);  // below the fold
    let found = false;
    act(() => { found = openNearestDiagram(); });
    expect(found).toBe(true);
    expect(overlaySrc()).toContain('two');
  });
});

describe('light/dark toggle', () => {
  const ui = (scope?: string) => (
    <PadThemeContext.Provider value={scope}><MarkdownView text={FENCES} reading /></PadThemeContext.Provider>
  );

  test('redraws the fences in the new palette, in place', async () => {
    const r = render(ui());
    await waitFor(() => expect(cards()).toHaveLength(3));
    const before = cards();
    mermaidApi.render.mockClear();
    r.rerender(ui('light-iris'));
    await waitFor(() => expect(mermaidApi.render).toHaveBeenCalledTimes(3));
    expect(cards()).toEqual(before); // same nodes: not remounted
  });

  test('a double-click right after the toggle still opens', async () => {
    const r = render(ui());
    await waitFor(() => expect(cards()).toHaveLength(3));
    r.rerender(ui('light-iris'));
    fireEvent.doubleClick(cards()[0]);
    expect(overlaySrc()).toContain('one');
  });
});

describe('the card says it expands', () => {
  test('is a button with a zoom cursor and an expand chip', async () => {
    render(<Mermaid source={'flowchart LR\n a --> b'} />);
    const card = await screen.findByRole('button', { name: 'open diagram full screen' });
    expect(card.className).toContain('cursor-zoom-in');
    expect(card).toHaveAttribute('tabindex', '0');
    const chip = within(card).getByText('expand');
    // hover or focus reveals it on a pointer device; a touch screen has no hover, so it is always there
    expect(chip.parentElement!.className).toContain('group-hover:opacity-100');
    expect(chip.parentElement!.className).toContain('[@media(hover:none)]:opacity-100');
  });

  test('the pane header still opens the standalone diagram through the stage', async () => {
    render(<Mermaid source={'flowchart LR\n a --> b'} />);
    await screen.findByRole('button', { name: 'open diagram full screen' });
    act(() => useDiagramStage.getState().setOpen(true));
    expect(screen.getByTestId('fullscreen-overlay')).toBeInTheDocument();
  });
});
