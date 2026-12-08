/** Full screen survives a push at phone width too (the sheet is the same pane). */
import { fireEvent, screen } from '@testing-library/react';
import { describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';

window.matchMedia = ((query: string) => ({
  matches: false, media: query, onchange: null,
  addEventListener: () => {}, removeEventListener: () => {},
  addListener: () => {}, removeListener: () => {}, dispatchEvent: () => false,
})) as unknown as typeof window.matchMedia;

vi.mock('../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));
vi.mock('./MarkdownView', () => ({
  default: ({ text }: { text: string }) => <div data-testid="markdown-stub">{text}</div>,
}));

const { Scratchpad } = await import('./Scratchpad');
const md = (text: string) => ({ kind: 'component', obj: { type: 'markdown', text } }) as never;

describe('pad full screen at phone width', () => {
  test('survives a new push', async () => {
    const a = render(<Scratchpad occupant={md('A')} onClose={() => {}} />);
    await screen.findByTestId('markdown-stub');
    fireEvent.click(screen.getByRole('button', { name: 'expand the scratchpad full screen' }));
    expect(screen.getAllByTestId('fullscreen-overlay')).toHaveLength(1);
    a.unmount();
    render(<Scratchpad occupant={md('B')} onClose={() => {}} />);
    expect(screen.getAllByTestId('fullscreen-overlay')).toHaveLength(1);
  });
});
