/**
 * Find in the conversation (search design §4.1, §4.3): the header icon, the
 * bar, and the registry binding — never a listener of its own.
 */
import { act, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { dispatcher } from '../../keys/dispatch';
import { useSearchUi } from '../../search/searchUi';
import { useConversation } from '../../store/slices';
import { renderWithProviders as render } from '../../testUtils';
import { Conversation } from './Conversation';

vi.mock('../../scratchpad/MarkdownView', () => ({
  default: ({ text }: { text: string }) => <div data-testid="markdown-stub">{text}</div>,
}));

function seed(lines: { kind: string; text: string; markdown?: boolean }[]) {
  useConversation.getState().apply(
    { lines, pending: [], speaking: {}, partial: '', turn_active: false, turn_tools: [], turn_count: 0 },
    1,
  );
}

const MOD = dispatcher.platform === 'mac' ? { metaKey: true } : { ctrlKey: true };
const press = (el: Element, init: KeyboardEventInit) => fireEvent.keyDown(el, init);

/** Home's column: the composer's own scope marker stands in for InputRow. */
function Column() {
  return (
    <div data-home-convo data-key-scope="conversation">
      <button type="button">composer</button>
      <Conversation />
    </div>
  );
}

const LINES = [
  { kind: 'you', text: 'where is the auth refactor' },
  { kind: 'claude', text: '  The auth refactor is half done.' },
  { kind: 'claude', text: '  Tokens move next, then auth tests.', markdown: true },
];

beforeEach(() => seed(LINES));
afterEach(() => seed([]));

describe('conversation find', () => {
  test('the icon is icon-only, named, and not the disabled-looking grey', () => {
    render(<Column />);
    const icon = screen.getByRole('button', { name: 'find in conversation' });
    expect(icon.textContent).toBe('');
    // At rest it has no outline and no fill: hover/focus variants may tint it,
    // and the ghost look's explicit `border-0` / `bg-transparent` are allowed.
    const atRest = icon.className.split(/\s+/).filter((c) => !c.includes(':'));
    expect(atRest.filter((c) => /^border(-|$)/.test(c) && c !== 'border-0')).toEqual([]);
    expect(atRest.filter((c) => /^bg[-]/.test(c) && !/^bg[-]transparent$/.test(c))).toEqual([]);
    expect(icon.className).not.toContain('text-fg-faint');
    expect(icon.className).toContain('vori-tap-min');
  });

  test('clicking it opens the bar and counts matches across plain and markdown text', () => {
    render(<Column />);
    expect(screen.queryByRole('search')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'find in conversation' }));
    const bar = screen.getByRole('search');
    const input = within(bar).getByRole('textbox', { name: 'find in conversation' });
    expect(input).toHaveFocus();
    fireEvent.change(input, { target: { value: 'auth' } });
    expect(within(bar).getByText('1 / 3')).toBeInTheDocument();
    fireEvent.click(within(bar).getByRole('button', { name: 'next match' }));
    expect(within(bar).getByText('2 / 3')).toBeInTheDocument();
    fireEvent.change(input, { target: { value: 'zzzz' } });
    expect(within(bar).getByText('no matches')).toBeInTheDocument();
    expect(within(bar).getByText(/loaded messages only/)).toBeInTheDocument();
  });

  test('the registry key opens it from the composer and is default-prevented', () => {
    render(<Column />);
    const composer = screen.getByRole('button', { name: 'composer' });
    composer.focus();
    expect(press(composer, { code: 'KeyF', key: 'f', ...MOD })).toBe(false);
    expect(screen.getByRole('search')).toBeInTheDocument();
  });

  test('outside the conversation the key is left alone for the browser', () => {
    render(<><div data-testid="memory"><button type="button">elsewhere</button></div><Column /></>);
    const other = screen.getByRole('button', { name: 'elsewhere' });
    expect(press(other, { code: 'KeyF', key: 'f', ...MOD })).toBe(true);
    expect(screen.queryByRole('search')).toBeNull();
  });

  test('the open key while open refocuses and selects the field', () => {
    render(<Column />);
    const composer = screen.getByRole('button', { name: 'composer' });
    composer.focus();
    press(composer, { code: 'KeyF', key: 'f', ...MOD });
    const input = screen.getByRole('textbox', { name: 'find in conversation' }) as HTMLInputElement;
    fireEvent.change(input, { target: { value: 'auth' } });
    composer.focus();
    press(composer, { code: 'KeyF', key: 'f', ...MOD });
    expect(input).toHaveFocus();
    expect(input.selectionStart).toBe(0);
    expect(input.selectionEnd).toBe(4);
  });

  test('Enter and Shift+Enter step, Escape closes and gives focus back', () => {
    render(<Column />);
    const composer = screen.getByRole('button', { name: 'composer' });
    composer.focus();
    press(composer, { code: 'KeyF', key: 'f', ...MOD });
    const input = screen.getByRole('textbox', { name: 'find in conversation' });
    fireEvent.change(input, { target: { value: 'auth' } });
    press(input, { code: 'Enter', key: 'Enter' });
    expect(screen.getByText('2 / 3')).toBeInTheDocument();
    press(input, { code: 'Enter', key: 'Enter', shiftKey: true });
    expect(screen.getByText('1 / 3')).toBeInTheDocument();
    press(input, { code: 'Escape', key: 'Escape' });
    expect(composer).toHaveFocus();
    expect(screen.getByRole('button', { name: 'find in conversation' })).toHaveAttribute('aria-expanded', 'false');
  });

  test('opening find unpins, so a streamed line does not scroll the match away', async () => {
    render(<Column />);
    const scroller = document.querySelector('.overflow-y-auto') as HTMLElement;
    Object.defineProperty(scroller, 'scrollHeight', { configurable: true, value: 1000 });
    const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 20)); });
    // pinned: new content follows to the end
    act(() => seed([...LINES, { kind: 'claude', text: '  one more' }]));
    await flush();
    expect(scroller.scrollTop).toBe(1000);
    scroller.scrollTop = 0;
    fireEvent.click(screen.getByRole('button', { name: 'find in conversation' }));
    act(() => seed([...LINES, { kind: 'claude', text: '  one more' }, { kind: 'claude', text: '  and another' }]));
    await flush();
    expect(scroller.scrollTop).toBe(0);
  });

  test('"search everything" hands the typed text to global search and closes the bar', () => {
    render(<Column />);
    fireEvent.click(screen.getByRole('button', { name: 'find in conversation' }));
    fireEvent.change(screen.getByRole('textbox', { name: 'find in conversation' }), { target: { value: 'auth' } });
    fireEvent.click(screen.getByRole('button', { name: 'search everything' }));
    expect(useSearchUi.getState()).toMatchObject({ open: true, seed: 'auth' });
    expect(screen.getByRole('button', { name: 'find in conversation' })).toHaveAttribute('aria-expanded', 'false');
    useSearchUi.setState({ open: false, seed: '', opener: null });
  });

  test('on a phone the same bar renders with finger-sized controls', () => {
    render(<Column />);
    fireEvent.click(screen.getByRole('button', { name: 'find in conversation' }));
    const bar = screen.getByRole('search');
    for (const name of ['previous match', 'next match', 'close find']) {
      expect(within(bar).getByRole('button', { name }).className).toContain('vori-tap-min');
    }
  });
});
