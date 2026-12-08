/**
 * Pad full screen is the user's choice, like light mode: a new push (which remounts
 * the pane under a new key) must not drop the user out of it. It ends when the pad
 * closes, never on a push, and never survives a reload.
 */
import { act, fireEvent, renderHook, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { useLive } from '../store/live';
import { useReview } from '../store/slices';
import { useView } from '../store/view';
import { useWiredStore } from '../store/wired';
import { Leaving } from '../app/motion';

const mockAct = vi.fn();
vi.mock('../connection/connection', () => ({
  connection: { act: (...a: unknown[]) => mockAct(...a), query: vi.fn() },
}));
vi.mock('../editor/MonacoPane', () => ({ default: () => <div data-testid="monaco-stub" /> }));
vi.mock('./MarkdownView', () => ({
  default: ({ text }: { text: string }) => <div data-testid="markdown-stub">{text}</div>,
}));

const { Scratchpad } = await import('./Scratchpad');
const { usePadSession } = await import('./padSession');
const { useScratchpadPanel } = await import('./panel');
const { useGlobalScratchpad, useGlobalScratchpadOwner } = await import('./occupant');

const md = (text: string) => ({ kind: 'component', obj: { type: 'markdown', text } }) as never;
const code = () => ({ kind: 'component', obj: { type: 'code', text: 'const x = 1', language: 'ts' } }) as never;
const overlay = () => screen.queryAllByTestId('fullscreen-overlay');
const expand = () => fireEvent.click(screen.getByRole('button', { name: 'expand the scratchpad full screen' }));

beforeEach(() => {
  localStorage.clear();
  usePadSession.getState().reset();
  useView.getState().set({ padLight: false });
  useReview.getState().apply({ active: null, lease_paths: [], pending: [] } as never, 1);
  useLive.getState().setConn('live');
  useWiredStore.getState().setFromHello({}, ['review_file', 'review_accept', 'review_abandon', 'review_select', 'review_defer'], [], undefined, []);
  mockAct.mockReset().mockImplementation(
    (act: string, _p: unknown, cb?: (ok: boolean, why: string, data?: unknown) => void) => {
      if (act === 'review_file') cb?.(true, '', { path: 'a.md', kind: 'document', text: 'reviewed doc' });
    },
  );
});
afterEach(() => vi.restoreAllMocks());

describe('pad full screen across a push', () => {
  test('survives a new push of the same type and of another type', async () => {
    const a = render(<Scratchpad occupant={md('A')} onClose={() => {}} />);
    await screen.findByTestId('markdown-stub');
    expand();
    expect(overlay()).toHaveLength(1);
    a.unmount(); // a push remounts the pane
    const b = render(<Scratchpad occupant={md('B')} onClose={() => {}} />);
    expect(overlay()).toHaveLength(1);
    b.unmount();
    render(<Scratchpad occupant={code()} onClose={() => {}} />);
    expect(overlay()).toHaveLength(1);
  });

  test('keeps the light scope on the overlay it comes back to', async () => {
    useView.getState().set({ theme: 'dark-iris', padLight: true });
    const a = render(<Scratchpad occupant={md('A')} onClose={() => {}} />);
    await screen.findByTestId('markdown-stub');
    expand();
    a.unmount();
    render(<Scratchpad occupant={md('B')} onClose={() => {}} />);
    expect(overlay()[0]).toHaveAttribute('data-theme', 'light-iris');
  });

  test('the pane that is fading out does not mount a second overlay', async () => {
    render(<Scratchpad occupant={md('A')} onClose={() => {}} />);
    await screen.findByTestId('markdown-stub');
    expand();
    render(<Leaving.Provider value><Scratchpad occupant={md('ghost')} onClose={() => {}} /></Leaving.Provider>);
    expect(overlay()).toHaveLength(1);
  });

  test('a review expanded to full screen stays full screen when a component replaces it', async () => {
    useReview.getState().apply({
      active: { id: 'rev_1', agent: 'x', base_version: 'v', files: ['a.md'], selection: {}, rewritten: [] },
      lease_paths: ['a.md'], pending: [],
    } as never, 2);
    const r = render(<Scratchpad occupant={{ kind: 'review' }} onClose={() => {}} />);
    await screen.findByTestId('markdown-stub');
    expand();
    expect(overlay()).toHaveLength(1);
    r.unmount();
    render(<Scratchpad occupant={md('pushed')} onClose={() => {}} />);
    expect(overlay()).toHaveLength(1);
  });

  test('leaving full screen by hand still works', async () => {
    render(<Scratchpad occupant={md('A')} onClose={() => {}} />);
    await screen.findByTestId('markdown-stub');
    expand();
    fireEvent.click(screen.getAllByRole('button', { name: 'exit full screen' })[0]);
    await waitFor(() => expect(overlay()).toHaveLength(0));
    expect(usePadSession.getState().expanded).toBe(false);
  });
});

describe('where full screen ends', () => {
  test('closing the pad clears it, so the next push opens normally', async () => {
    const { result } = renderHook(() => useScratchpadPanel(useGlobalScratchpadOwner()));
    act(() => useGlobalScratchpad.getState().push({ type: 'markdown', text: 'A' } as never));
    expect(result.current.open).toBe(true);
    act(() => usePadSession.getState().setExpanded(true));
    act(() => useGlobalScratchpad.getState().clear()); // × / voice hide / autoclose all land here
    expect(result.current.open).toBe(false);
    expect(usePadSession.getState().expanded).toBe(false);
    act(() => useGlobalScratchpad.getState().push({ type: 'markdown', text: 'B' } as never));
    expect(usePadSession.getState().expanded).toBe(false);
  });

  test('a push while open does NOT clear it', () => {
    renderHook(() => useScratchpadPanel(useGlobalScratchpadOwner()));
    act(() => useGlobalScratchpad.getState().push({ type: 'markdown', text: 'A' } as never));
    act(() => usePadSession.getState().setExpanded(true));
    act(() => useGlobalScratchpad.getState().push({ type: 'markdown', text: 'B' } as never));
    expect(usePadSession.getState().expanded).toBe(true);
  });

  test('does not survive a reload', async () => {
    usePadSession.getState().setExpanded(true);
    vi.resetModules();
    const fresh = await import('./padSession');
    expect(fresh.usePadSession.getState().expanded).toBe(false);
    expect(localStorage.getItem('vori.view.v1') ?? '').not.toContain('expanded');
  });
});
