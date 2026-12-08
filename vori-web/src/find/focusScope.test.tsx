/**
 * Panel find shadows the browser's Ctrl/Cmd+F only where it does a better job
 * (search design §5, S5): with focus inside the conversation or the feed.
 * Everywhere else the registry leaves the event alone — no preventDefault — so
 * the browser's own find still opens.
 */
import { fireEvent, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { createDispatcher, dispatcher } from '../keys/dispatch';
import { defaultChord } from '../keys/registry';
import { useConversation } from '../store/slices';
import { renderWithProviders } from '../testUtils';
import { Conversation } from '../screens/home/Conversation';

vi.mock('../scratchpad/MarkdownView', () => ({ default: ({ text }: { text: string }) => <div>{text}</div> }));

const platform = dispatcher.platform;
const MOD = platform === 'mac' ? { metaKey: true } : { ctrlKey: true };
const findKey = (extra: KeyboardEventInit = {}) => ({ code: 'KeyF', key: 'f', ...MOD, ...extra });

beforeEach(() => {
  useConversation.getState().apply(
    { lines: [{ kind: 'claude', text: '  hello there' }], pending: [], speaking: {}, partial: '', turn_active: false, turn_tools: [], turn_count: 0 },
    1,
  );
});
afterEach(() => {
  dispatcher.applyOverrides(undefined);
  useConversation.getState().apply({ lines: [], pending: [], speaking: {}, partial: '', turn_active: false, turn_tools: [], turn_count: 0 }, 1);
});

describe('focus-scoped find key', () => {
  test('focus on the transcript itself opens find and the event is default-prevented', () => {
    renderWithProviders(<Conversation />);
    const root = document.querySelector('[data-key-scope="conversation"]') as HTMLElement;
    root.focus();
    expect(fireEvent.keyDown(root, findKey())).toBe(false);
    expect(screen.getByRole('search')).toBeInTheDocument();
  });

  test('focus on Memory or Settings content is not prevented', () => {
    renderWithProviders(<><Conversation /><main data-testid="memory"><input aria-label="memory search" /></main></>);
    const input = screen.getByLabelText('memory search');
    input.focus();
    expect(fireEvent.keyDown(input, findKey())).toBe(true);
    expect(screen.queryByRole('search')).toBeNull();
  });

  test('focus in xterm is not prevented, even inside a conversation scope', () => {
    renderWithProviders(
      <div data-key-scope="conversation" data-home-convo>
        <div data-key-scope="terminal"><textarea aria-label="xterm helper" /></div>
        <Conversation />
      </div>,
    );
    const term = screen.getByLabelText('xterm helper');
    term.focus();
    expect(fireEvent.keyDown(term, findKey())).toBe(true);
    expect(screen.queryByRole('search')).toBeNull();
  });

  test('the default chord is Cmd on macOS and Ctrl elsewhere', () => {
    expect(defaultChord('search.panel', 'mac')).toBe('Mod+KeyF');
    const mac = createDispatcher('mac');
    const win = createDispatcher('win');
    const hits: string[] = [];
    mac.subscribe('search.panel', () => { hits.push('mac'); });
    win.subscribe('search.panel', () => { hits.push('win'); });
    const el = document.createElement('div');
    el.setAttribute('data-key-scope', 'conversation');
    const ev = (init: object) => ({ code: 'KeyF', ctrlKey: false, altKey: false, shiftKey: false, metaKey: false, isComposing: false, target: el, preventDefault() {}, ...init });
    expect(mac.handle(ev({ metaKey: true }))).toBe(true);
    expect(mac.handle(ev({ ctrlKey: true }))).toBe(false);
    expect(win.handle(ev({ ctrlKey: true }))).toBe(true);
    expect(win.handle(ev({ metaKey: true }))).toBe(false);
    expect(hits).toEqual(['mac', 'win']);
  });

  test("a user's override replaces the default: the old chord stops opening find", () => {
    renderWithProviders(<Conversation />);
    const root = document.querySelector('[data-key-scope="conversation"]') as HTMLElement;
    root.focus();
    dispatcher.applyOverrides({ 'search.panel': { [platform]: 'Mod+Shift+KeyG' } });
    expect(fireEvent.keyDown(root, findKey())).toBe(true);
    expect(screen.queryByRole('search')).toBeNull();
    expect(fireEvent.keyDown(root, findKey({ code: 'KeyG', key: 'g', shiftKey: true }))).toBe(false);
    expect(screen.getByRole('search')).toBeInTheDocument();
  });
});
