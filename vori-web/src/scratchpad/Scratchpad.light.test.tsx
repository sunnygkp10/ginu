/**
 * The pad's light reading mode is the user's choice: it survives a new push (which
 * remounts the pane) and a page reload, until the user flips it back.
 */
import { fireEvent, screen } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { useView } from '../store/view';

vi.mock('../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));
vi.mock('./MarkdownView', () => ({
  default: ({ text }: { text: string }) => <div data-testid="markdown-stub">{text}</div>,
}));

const { Scratchpad } = await import('./Scratchpad');

const md = (text: string) => ({ kind: 'component', obj: { type: 'markdown', text } }) as never;
const toggle = () => screen.getByRole('button', { name: /read in/ });

beforeEach(() => {
  localStorage.clear();
  useView.getState().set({ padLight: false });
});

describe('scratchpad light mode', () => {
  test('survives a new push', async () => {
    const a = render(<Scratchpad occupant={md('A')} onClose={() => {}} />);
    await screen.findByTestId('markdown-stub');
    expect(toggle()).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(toggle());
    expect(toggle()).toHaveAttribute('aria-pressed', 'true');
    a.unmount(); // a push remounts the pane
    render(<Scratchpad occupant={md('B')} onClose={() => {}} />);
    await screen.findByTestId('markdown-stub');
    expect(toggle()).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(toggle());
    expect(toggle()).toHaveAttribute('aria-pressed', 'false');
  });

  test('survives a reload', async () => {
    useView.getState().set({ padLight: true });
    vi.resetModules();
    const fresh = await import('../store/view');
    expect(fresh.useView.getState().padLight).toBe(true);
  });
});
