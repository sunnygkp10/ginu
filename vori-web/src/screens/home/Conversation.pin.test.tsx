/**
 * The composer box lives under the column (InputRow), so the transcript only
 * has to keep following the newest line as the box grows.
 *
 * Where the transcript lands: always the newest message on a first opening,
 * a fresh connect and a reconnect — including while history is still arriving
 * in pages — and only a person's own scroll-up keeps a mid-history position.
 *
 * jsdom has no layout, so the scroller's geometry is faked: scrollHeight grows
 * with the amount of rendered text, clientHeight is fixed.
 */
import { act, fireEvent, screen } from '@testing-library/react';
import { renderWithProviders as render } from '../../testUtils';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import { useConversation } from '../../store/slices';
import { useLive } from '../../store/live';
import { connection } from '../../connection/connection';
import { Conversation } from './Conversation';
import type { ConversationLine } from 'vori-types';

vi.mock('../../connection/connection', () => ({
  connection: { query: vi.fn(), command: vi.fn() },
}));

const ROW = 10; // px per character of transcript
const VIEW = 400;

function lines(n: number): ConversationLine[] {
  return Array.from({ length: n }, (_, i) => ({ kind: 'you', text: `message ${i}` }) as ConversationLine);
}

function seed(n: number, seq = 1) {
  useConversation.getState().apply(
    { lines: lines(n), pending: [], speaking: {}, partial: '', turn_active: false, turn_tools: [], turn_count: 0 },
    seq,
  );
}

const scroller = () => document.querySelector('[data-search-root="conversation"]') as HTMLDivElement;

beforeEach(() => {
  vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement) {
    return this.getAttribute('data-search-root') ? (this.textContent ?? '').length * ROW : 0;
  });
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (this: HTMLElement) {
    return this.getAttribute('data-search-root') ? VIEW : 0;
  });
  vi.mocked(connection.query).mockReset().mockResolvedValue({ conv: '', turns: [], has_more: false, started_at: '' });
  useLive.setState({ conn: 'live' });
});

afterEach(() => {
  vi.restoreAllMocks();
});

const bottom = () => scroller().scrollHeight;
const mount = () => render(<MemoryRouter><Conversation /></MemoryRouter>);
const flush = () => act(async () => { await Promise.resolve(); });

/** The composer lives under the column now and grows with its text; the
 *  scroller sees only its own box shrink. Capture the observer to fire it. */
let resized: Array<() => void> = [];
beforeEach(() => {
  resized = [];
  vi.stubGlobal('ResizeObserver', class {
    constructor(cb: () => void) { resized.push(cb); }
    observe() {}
    disconnect() {}
    unobserve() {}
  });
});
afterEach(() => { vi.unstubAllGlobals(); });
const resize = () => act(() => { resized.forEach((cb) => cb()); });

describe('the composer sits under the transcript, not in it', () => {
  test('the conversation renders no draft of its own', async () => {
    seed(5);
    mount();
    await flush();
    expect(document.querySelector('[data-draft]')).toBeNull();
    expect(screen.queryByLabelText('message')).toBeNull();
  });

  test('pinned: the composer growing shrinks the scroller and the newest line stays in view', async () => {
    seed(20);
    mount();
    await flush();
    expect(scroller().scrollTop).toBe(bottom());
    scroller().scrollTop = 100; // what a shorter viewport does to the offset
    resize();
    expect(scroller().scrollTop).toBe(bottom());
  });

  test('scrolled up to read: a resize does not yank the view; latest returns', async () => {
    seed(40);
    mount();
    await flush();
    fireEvent.wheel(scroller());
    scroller().scrollTop = 300;
    fireEvent.scroll(scroller());
    resize();
    expect(scroller().scrollTop).toBe(300);
    fireEvent.click(screen.getByLabelText('jump to the latest'));
    expect(scroller().scrollTop).toBe(bottom());
  });
});

describe('Conversation pin to newest', () => {
  test('first connect: lands on the newest message, and holds as history arrives in pages', async () => {
    seed(0);
    mount();
    seed(10, 2);
    await flush();
    expect(scroller().scrollTop).toBe(bottom());
    // later pages of the replay land after mount; no scroll event is needed
    // from anyone for the view to stay at the end
    seed(30, 3);
    await flush();
    expect(scroller().scrollTop).toBe(bottom());
    // a layout-driven scroll event mid-load must not unpin
    scroller().scrollTop = 500;
    fireEvent.scroll(scroller());
    seed(60, 4);
    await flush();
    expect(scroller().scrollTop).toBe(bottom());
    expect(screen.queryByLabelText('jump to the latest')).toBeNull();
  });

  test('reconnect: returns to the newest message even from mid-history', async () => {
    seed(40);
    mount();
    await flush();
    fireEvent.wheel(scroller());
    scroller().scrollTop = 300;
    fireEvent.scroll(scroller());
    expect(screen.getByLabelText('jump to the latest')).toBeTruthy();

    act(() => useLive.setState({ conn: 'reconnecting' }));
    seed(45, 2);
    act(() => useLive.setState({ conn: 'live' }));
    await flush();
    expect(scroller().scrollTop).toBe(bottom());
    expect(screen.queryByLabelText('jump to the latest')).toBeNull();
  });

  test('user scrolled up: incoming messages do not move them, and latest returns', async () => {
    seed(40);
    mount();
    await flush();
    fireEvent.wheel(scroller());
    scroller().scrollTop = 300;
    fireEvent.scroll(scroller());

    seed(41, 2);
    await flush();
    expect(scroller().scrollTop).toBe(300);
    const latest = screen.getByLabelText('jump to the latest');

    fireEvent.click(latest);
    expect(scroller().scrollTop).toBe(bottom());
  });
});
