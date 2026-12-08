/**
 * The pending chat line (remote-state-transport design §8.4, build L5):
 * `Draft.send` used to clear the field and show nothing until the
 * `conversation` patch came back — up to 500ms of "did that even go
 * through?" on a relay pair. `connection.act` is mocked (same pattern
 * StatisticsDisclosure.test.tsx uses) so these tests exercise InputRow's
 * own pending-line bookkeeping without a real socket.
 */
import { act, fireEvent, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { useLive } from '../store/live';
import { usePendingSay } from '../store/pendingSay';
import { useWiredStore } from '../store/wired';
import { Draft } from './Draft';
import { runCommand } from './CommandMenu';
import { MuteButtons } from './VoiceBar';

const send = vi.fn((..._args: unknown[]) => 'rid-1');
vi.mock('../connection/connection', () => ({
  connection: { act: (...args: unknown[]) => send(...args), query: () => new Promise(() => {}) },
  QueryError: class QueryError extends Error {},
}));

beforeEach(() => {
  send.mockClear();
  usePendingSay.getState().clear();
  useWiredStore.setState({ ready: true, slices: new Set(), acts: new Set(['say']) });
});

afterEach(() => {
  usePendingSay.getState().clear();
});

function typeAndSend(text: string) {
  const input = screen.getByLabelText('message') as HTMLTextAreaElement;
  fireEvent.change(input, { target: { value: text } });
  fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });
  return input;
}

test('sending draws a pending line at once, before any ack', () => {
  useLive.getState().setConn('live');
  render(<Draft />);
  typeAndSend('ship the retry migration');

  expect(send).toHaveBeenCalledWith('say', { text: 'ship the retry migration' }, expect.any(Function));
  expect(usePendingSay.getState().pending).toEqual({
    rid: 'rid-1', text: 'ship the retry migration', failed: null,
  });
});

test('the draft clears the instant it sends, same as before', () => {
  useLive.getState().setConn('live');
  render(<Draft />);
  const input = typeAndSend('ship the retry migration');
  expect(input.value).toBe('');
});

test('not connected: the discard toast is the only signal — no pending line left stuck forever', () => {
  useLive.getState().setConn('reconnecting');
  render(<Draft />);
  typeAndSend('ship the retry migration');
  expect(usePendingSay.getState().pending).toBeNull();
});

test('a failed ack marks the pending line with the reason and restores the text to the field', () => {
  useLive.getState().setConn('live');
  render(<Draft />);
  const input = typeAndSend('ship the retry migration');

  const onAck = send.mock.calls[0][2] as (ok: boolean, why: string, data: unknown) => void;
  act(() => { onAck(false, 'not connected', null); });

  expect(usePendingSay.getState().pending).toMatchObject({
    text: 'ship the retry migration', failed: 'not connected',
  });
  expect(input.value).toBe('ship the retry migration');
});

test('an ok ack leaves the pending line alone — Conversation reconciles it against the append', () => {
  useLive.getState().setConn('live');
  render(<Draft />);
  typeAndSend('ship the retry migration');

  const onAck = send.mock.calls[0][2] as (ok: boolean, why: string, data: unknown) => void;
  act(() => { onAck(true, '', null); });

  expect(usePendingSay.getState().pending).toEqual({
    rid: 'rid-1', text: 'ship the retry migration', failed: null,
  });
});

// ── keys (keybindings P4b): Enter sends, Escape clears — through the dispatcher ──
import { dispatcher } from '../keys/dispatch';
import { useConversation } from '../store/slices';

const field = () => screen.getByRole('textbox') as HTMLTextAreaElement;
afterEach(() => { useConversation.getState().apply({ ...useConversation.getState().data, partial: '' }, 99); });
const pressKey = (el: Element, init: { key: string; code: string; shiftKey?: boolean; metaKey?: boolean; ctrlKey?: boolean }) =>
  fireEvent.keyDown(el, init);
const ENTER = { key: 'Enter', code: 'Enter' };
const ESC = { key: 'Escape', code: 'Escape' };

test('Enter in the field sends what is typed; Enter on an empty field sends nothing', () => {
  useLive.getState().setConn('live');
  render(<Draft />);
  pressKey(field(), ENTER);
  expect(send).not.toHaveBeenCalled();
  fireEvent.change(field(), { target: { value: 'hello there' } });
  pressKey(field(), ENTER);
  expect(send).toHaveBeenCalledWith('say', { text: 'hello there' }, expect.any(Function));
  expect(field().value).toBe('');
});

test('Escape on a typed slash command clears it; Escape on a plain empty field does nothing', () => {
  useLive.getState().setConn('live');
  useWiredStore.setState({ ready: true, slices: new Set(), acts: new Set(['say', 'session_command']), queries: new Set(['session.commands']) });
  render(<Draft />);
  const ev = pressKey(field(), ESC);
  expect(ev).toBe(true); // not preventDefaulted: there was nothing to clear
  fireEvent.change(field(), { target: { value: '/he' } });
  expect(pressKey(field(), ESC)).toBe(false); // preventDefaulted: it cleared
  expect(field().value).toBe('');
});

test('Escape dismisses a stuck partial, and Enter then does not send the dismissed guess', () => {
  useLive.getState().setConn('live');
  useConversation.getState().apply({ ...useConversation.getState().data, partial: 'half heard words' }, 1);
  render(<Draft />);
  expect(screen.getByText('half heard words')).toBeInTheDocument();
  pressKey(field(), ESC);
  expect(screen.queryByText('half heard words')).toBeNull();
  pressKey(field(), ENTER);
  expect(send).not.toHaveBeenCalled();
});

test('Backspace and Delete dismiss a stuck partial; a click does not; typed text keeps its own Backspace', () => {
  useLive.getState().setConn('live');
  useConversation.getState().apply({ ...useConversation.getState().data, partial: 'half heard words' }, 1);
  const { unmount } = render(<Draft />);
  expect(screen.getByText('half heard words')).toBeInTheDocument();
  expect(pressKey(field(), { key: 'Backspace', code: 'Backspace' })).toBe(false);
  expect(screen.queryByText('half heard words')).toBeNull();
  pressKey(field(), ENTER);
  expect(send).not.toHaveBeenCalled();
  unmount();

  useConversation.getState().apply({ ...useConversation.getState().data, partial: 'other words' }, 2);
  const second = render(<Draft />);
  pressKey(field(), { key: 'Delete', code: 'Delete' });
  expect(screen.queryByText('other words')).toBeNull();
  second.unmount();

  // a click places the caret to edit; it never throws away words being said
  useConversation.getState().apply({ ...useConversation.getState().data, partial: 'third words' }, 3);
  const third = render(<Draft />);
  fireEvent.click(field());
  expect(screen.getByText('third words')).toBeInTheDocument();
  third.unmount();

  render(<Draft />);
  fireEvent.change(field(), { target: { value: 'typed' } });
  expect(pressKey(field(), { key: 'Backspace', code: 'Backspace' })).toBe(true); // not ours
});

test('with two input rows mounted, Enter sends only the one it was pressed in', () => {
  useLive.getState().setConn('live');
  render(<><Draft /><Draft /></>);
  const [first, second] = screen.getAllByRole('textbox') as HTMLTextAreaElement[];
  fireEvent.change(first, { target: { value: 'from the first' } });
  fireEvent.change(second, { target: { value: 'from the second' } });
  pressKey(first, ENTER);
  expect(send).toHaveBeenCalledTimes(1);
  expect(send).toHaveBeenCalledWith('say', { text: 'from the first' }, expect.any(Function));
});

test('the composer is a bordered raised box with Attach and Send beside it', () => {
  useLive.getState().setConn('live');
  useWiredStore.setState({ ready: true, slices: new Set(), acts: new Set(['say', 'attach']) });
  const { container } = render(<Draft />);
  const box = container.querySelector('[data-draft-box]') as HTMLElement;
  for (const c of ['border', 'border-control-edge', 'bg-raised', 'rounded-md']) expect(box.className).toContain(c);
  expect(box.contains(field())).toBe(true);
  expect(container.querySelector('[data-prompt]')).toBeNull();
  expect(field().getAttribute('aria-label')).toBe('message');
  // Attach and Send are siblings of the box, not inside it
  const row = box.parentElement!;
  expect(row.contains(screen.getByLabelText('attach a file'))).toBe(true);
  expect(row.contains(screen.getByLabelText('send'))).toBe(true);
  expect(box.contains(screen.getByLabelText('send'))).toBe(false);
});

test('the hint shows while the draft is empty and is gone once text is present', () => {
  useLive.getState().setConn('live');
  useWiredStore.setState({ ready: true, slices: new Set(), acts: new Set(['say']) });
  render(<Draft />);
  expect(field().placeholder).toBe('Say something, or type it.');
  // the hint is the muted token; the typed colour stays the foreground token
  expect(field().className).toContain('placeholder:text-fg-faint');
  expect(field().className).toContain('text-fg');
  fireEvent.change(field(), { target: { value: 'x' } });
  expect(field().placeholder).toBe('');
  expect(field().value).toBe('x');
});

test('the voice bar no longer carries an Attach button; the composer does', () => {
  useWiredStore.setState({ ready: true, slices: new Set(), acts: new Set(['attach', 'mic_mute', 'say']) });
  const { unmount } = render(<MuteButtons />);
  expect(screen.queryByLabelText('attach a file')).toBeNull();
  unmount();
  render(<Draft />);
  expect(screen.getAllByLabelText('attach a file')).toHaveLength(1);
});

test('with the send action unbound Enter does nothing; rebound to Mod+Enter only that sends', () => {
  useLive.getState().setConn('live');
  render(<Draft />);
  fireEvent.change(field(), { target: { value: 'draft' } });
  dispatcher.setBindings({ ...dispatcher.getBindings(), 'conversation.send': null });
  pressKey(field(), ENTER);
  expect(send).not.toHaveBeenCalled();
  dispatcher.applyOverrides({ 'conversation.send': { [dispatcher.platform]: 'Mod+Enter' } });
  pressKey(field(), ENTER);
  expect(send).not.toHaveBeenCalled();
  pressKey(field(), { ...ENTER, ...(dispatcher.platform === 'mac' ? { metaKey: true } : { ctrlKey: true }) });
  expect(send).toHaveBeenCalledTimes(1);
  dispatcher.applyOverrides(undefined);
});

// ── the redesigned draft: Enter commits, Shift+Enter adds a line, IME never sends ──
const SHIFT_ENTER = { key: 'Enter', code: 'Enter', shiftKey: true };

test('Shift+Enter inserts a new line at the caret and sends nothing', () => {
  useLive.getState().setConn('live');
  render(<Draft />);
  fireEvent.change(field(), { target: { value: 'first second' } });
  field().setSelectionRange(5, 5);
  expect(pressKey(field(), SHIFT_ENTER)).toBe(false); // handled (preventDefaulted)
  expect(field().value).toBe('first\n second');
  expect(send).not.toHaveBeenCalled();
});

test('an Enter pressed during IME composition does not send', () => {
  useLive.getState().setConn('live');
  render(<Draft />);
  fireEvent.change(field(), { target: { value: 'にほん' } });
  fireEvent.keyDown(field(), { ...ENTER, isComposing: true, keyCode: 229 });
  expect(send).not.toHaveBeenCalled();
  expect(field().value).toBe('にほん');
  // the same key once composition has ended is a send
  fireEvent.keyDown(field(), ENTER);
  expect(send).toHaveBeenCalledTimes(1);
});

test('a multi-line draft sends whole, newlines intact', () => {
  useLive.getState().setConn('live');
  render(<Draft />);
  fireEvent.change(field(), { target: { value: 'one\ntwo' } });
  pressKey(field(), ENTER);
  expect(send).toHaveBeenCalledWith('say', { text: 'one\ntwo' }, expect.any(Function));
});

test('the box grows with its text up to 40% of the window, then scrolls inside itself', () => {
  render(<Draft />);
  const box = field().parentElement!;
  expect(box.className).toContain('max-h-[40dvh]');
  expect(box.className).toContain('overflow-y-auto');
  expect(field().className).toContain('overflow-hidden');
  expect(field().getAttribute('rows')).toBe('1');
  expect(field().style.maxHeight).toBe('');
  // growth is the hidden mirror sharing the textarea's grid cell: it carries the
  // same words, so the cell is as tall as the wrapped (and newline-split) text
  const mirror = box.firstElementChild as HTMLElement;
  expect(mirror.getAttribute('aria-hidden')).toBe('true');
  fireEvent.change(field(), { target: { value: 'one\ntwo\nthree\nfour' } });
  expect(mirror.textContent).toBe('one\ntwo\nthree\nfour ');
  expect(mirror.className).toContain('whitespace-pre-wrap');
  expect(field().className).toContain('whitespace-pre-wrap');
  expect(mirror.className).toContain('[grid-area:1/1]');
  expect(field().className).toContain('[grid-area:1/1]');
});

test('a dictated partial wraps inside the box: no nowrap overlay, no scrollLeft', () => {
  useConversation.getState().apply({ ...useConversation.getState().data, partial: 'so what I want is a very long sentence that keeps going' }, 6);
  const { container } = render(<Draft />);
  const heard = screen.getByText(/so what I want is a very long/);
  expect(heard.closest('[data-draft-box]')).not.toBeNull();
  expect(heard.className).toContain('whitespace-pre-wrap');
  expect(heard.className).toContain('break-words');
  expect(container.innerHTML).not.toContain('whitespace-nowrap');
});

test('dictation shows in the same draft, dim, and typing takes over', () => {
  useConversation.getState().apply({ ...useConversation.getState().data, partial: 'so what I want is' }, 5);
  render(<Draft />);
  const heard = screen.getByText('so what I want is');
  expect(heard.closest('[data-draft]')).not.toBeNull();
  fireEvent.change(field(), { target: { value: 'typed' } });
  expect(field().value).toBe('typed');
});

function setTouch(on: boolean) {
  vi.stubGlobal('matchMedia', (q: string) => ({
    matches: on && q.includes('coarse'), media: q,
    addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {},
  }));
}
afterEach(() => { vi.unstubAllGlobals(); });

test('with a mouse the send button is still there, dim when empty and live with text; Enter sends', () => {
  setTouch(false);
  useLive.getState().setConn('live');
  render(<Draft />);
  expect((screen.getByLabelText('send') as HTMLButtonElement).disabled).toBe(true);
  fireEvent.change(field(), { target: { value: 'hi' } });
  expect((screen.getByLabelText('send') as HTMLButtonElement).disabled).toBe(false);
  pressKey(field(), ENTER);
  expect(send).toHaveBeenCalledWith('say', { text: 'hi' }, expect.any(Function));
});

test('on a touch device there is a send button, and Enter is left to be a new line', () => {
  setTouch(true);
  useLive.getState().setConn('live');
  render(<Draft />);
  fireEvent.change(field(), { target: { value: 'from a phone' } });
  pressKey(field(), ENTER);
  expect(send).not.toHaveBeenCalled();
  fireEvent.click(screen.getByLabelText('send'));
  expect(send).toHaveBeenCalledWith('say', { text: 'from a phone' }, expect.any(Function));
});

// `/remeasure` finished, but its output panel stayed over the
// composer for good — no close control, no timer, and the 15 s ack deadline
// meant a still-running command read as a failure. Every slash command's
// panel must settle: close on ×, clear itself after the hold, show that it
// is running, and wait as long as the session says the command needs.
function runSlash(line: string) {
  useLive.getState().setConn('live');
  useWiredStore.setState({ ready: true, slices: new Set(), acts: new Set(['say', 'session_command']), queries: new Set(['session.commands']) });
  render(<Draft />);
  fireEvent.change(field(), { target: { value: line } });
  pressKey(field(), ENTER);
  const call = send.mock.calls.find((c) => c[0] === 'session_command')!;
  return call as unknown as [string, unknown, (ok: boolean, why: string, data?: unknown) => void, unknown];
}

test('a finished command panel has a close control that dismisses it', () => {
  const [, , ack] = runSlash('/remeasure');
  expect(screen.getByRole('status').textContent).toMatch(/running/);
  act(() => ack(true, '', { output: ['re-measuring the room…', 'reconnected (speaker mode)'] }));
  expect(screen.getByText(/reconnected \(speaker mode\)/)).toBeInTheDocument();
  fireEvent.click(screen.getByLabelText('close command output'));
  expect(screen.queryByText(/reconnected \(speaker mode\)/)).toBeNull();
});

test('a finished command panel clears itself, success or failure', () => {
  vi.useFakeTimers();
  try {
    const [, , ack] = runSlash('/remeasure');
    act(() => ack(true, '', { output: ['done'] }));
    expect(screen.getByText('done')).toBeInTheDocument();
    act(() => { vi.advanceTimersByTime(16_000); });
    expect(screen.queryByText('done')).toBeNull();
    expect(screen.queryByLabelText('close command output')).toBeNull();
  } finally { vi.useRealTimers(); }
});

test('a failed or timed-out command settles too', () => {
  vi.useFakeTimers();
  try {
    const [, , ack] = runSlash('/remeasure');
    act(() => ack(false, 'timeout: no reply after 190s'));
    expect(screen.getByText(/timeout: no reply/)).toBeInTheDocument();
    act(() => { vi.advanceTimersByTime(16_000); });
    expect(screen.queryByText(/timeout: no reply/)).toBeNull();
  } finally { vi.useRealTimers(); }
});

test('a command the session says is slow is waited for past the 15 s default', () => {
  runCommand('remeasure', '', () => {}, 180);
  expect(send.mock.calls.at(-1)![3]).toEqual({ timeoutMs: 190_000 });
  runCommand('help', '', () => {}, 15);
  expect(send.mock.calls.at(-1)![3]).toBeUndefined();
});
