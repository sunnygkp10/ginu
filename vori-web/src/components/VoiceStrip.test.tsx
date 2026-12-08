/** Mobile nav v2 C3: the phone's voice strip. */
import { act, fireEvent, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { useConversationScroll } from '../screens/home/conversationScroll';
import { useLive } from '../store/live';
import { useConversation, useSession } from '../store/slices';
import { useWiredStore } from '../store/wired';
import { VoiceStrip } from './VoiceStrip';

vi.mock('../app/useBreakpoint', () => ({ useIsDesktop: () => false }));
vi.mock('../connection/connection', () => ({ connection: { act: vi.fn(), wake: vi.fn() } }));

type Settable = { setState: (p: Record<string, unknown>) => void; getState: () => { data: unknown } };
const set = (s: unknown, patch: Record<string, unknown>) => (s as Settable).setState(patch);
const merge = (s: unknown, patch: Record<string, unknown>) =>
  set(s, { data: { ...((s as Settable).getState().data as object), ...patch } });

beforeEach(() => {
  useWiredStore.getState().setFromHello({ session: 1 }, ['mic_mute', 'speaker_mute', 'pause']);
  set(useSession, { version: 1 });
  merge(useSession, { activity: 'listening', paused: false, mic_muted: false, speaker_muted: false });
  set(useConversation, { version: 1 });
  class Stub { observe() {} unobserve() {} disconnect() {} }
  window.ResizeObserver ??= Stub;
});
afterEach(() => {
  set(useSession, { version: -1 });
  set(useConversation, { version: -1 });
  useLive.setState({ conn: 'live', staleS: null, syncingSlices: [] });
  useConversationScroll.setState({ toEnd: null });
});

function Where() { return <span data-testid="at">{useLocation().pathname}</span>; }
function strip(path = '/agents') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <VoiceStrip />
      <Routes><Route path="*" element={<Where />} /></Routes>
    </MemoryRouter>,
  );
}

test('exactly three controls — mic, speaker, pause — and no sliders button', () => {
  strip();
  const names = screen.getAllByRole('button').map((b) => b.getAttribute('aria-label'));
  expect(names).toEqual(['mute microphone', 'mute speaker', 'pause — hold the conversation']);
  expect(screen.queryByRole('button', { name: 'choose microphone and speaker' })).toBeNull();
});

test('it keeps the state word and the live level signal as status, not buttons', () => {
  const { container } = strip();
  expect(screen.getByText('LISTENING')).toBeTruthy();
  // the plinth: five bars
  expect(container.querySelectorAll('span[aria-hidden] > span').length).toBeGreaterThanOrEqual(5);
  act(() => { merge(useSession, { activity: 'speaking' }); });
  expect(screen.getByText('SPEAKING')).toBeTruthy();
});

test('before the session has arrived it shows a placeholder, not a guessed state word', () => {
  set(useSession, { version: -1 });
  strip();
  expect(screen.getByRole('status', { name: 'Loading voice state' })).toBeTruthy();
  expect(screen.queryByText('MUTED')).toBeNull();
  expect(screen.queryByText('LISTENING')).toBeNull();
});

test('speaking shows the state word only: no sentence, no hairline', () => {
  merge(useSession, { activity: 'speaking' });
  merge(useConversation, { speaking: { text: 'Hello there friend', spoken_chars: 9 } });
  strip();
  expect(screen.getByText('SPEAKING')).toBeTruthy();
  expect(screen.queryByText('Hello there friend')).toBeNull();
  expect(screen.queryByTestId('strip-sentence')).toBeNull();
  expect(screen.queryByTestId('strip-progress')).toBeNull();
});

test('a connection word shows while speaking', () => {
  merge(useSession, { activity: 'speaking' });
  merge(useConversation, { speaking: { text: 'Hello there friend', spoken_chars: 3 } });
  act(() => { useLive.setState({ conn: 'live', syncingSlices: ['session'] }); });
  strip();
  expect(screen.getByText('syncing')).toBeTruthy();
  expect(screen.queryByTestId('strip-sentence')).toBeNull();
});

test('reconnecting is shown in the strip', () => {
  act(() => { useLive.setState({ conn: 'reconnecting' }); });
  strip();
  expect(screen.getAllByText(/reconnecting/i).length).toBeGreaterThan(0);
});

test('a tap on the strip body away from Home goes Home', () => {
  strip('/agents');
  fireEvent.click(screen.getByRole('group', { name: 'voice' }));
  expect(screen.getByTestId('at')).toHaveTextContent('/');
});

test('a tap on Home scrolls the transcript to the latest line instead', () => {
  const toEnd = vi.fn();
  useConversationScroll.setState({ toEnd });
  strip('/');
  fireEvent.click(screen.getByRole('group', { name: 'voice' }));
  expect(toEnd).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId('at')).toHaveTextContent('/');
});

test('a tap on one of the three controls does not also navigate or scroll', () => {
  const toEnd = vi.fn();
  useConversationScroll.setState({ toEnd });
  strip('/agents');
  fireEvent.click(screen.getByRole('button', { name: 'mute microphone' }));
  expect(screen.getByTestId('at')).toHaveTextContent('/agents');
  expect(toEnd).not.toHaveBeenCalled();
});

test('a divider sits only between two controls, never after the last one', () => {
  const { container, unmount } = strip();
  // mic | speaker | pause: two lines
  expect(container.querySelectorAll('[data-divider="bar"]').length).toBe(2);
  unmount();
  useWiredStore.getState().setFromHello({ session: 1 }, ['mic_mute', 'speaker_mute']);
  const bare = strip();
  // no pause, no incognito: speaker is last, so one line only
  expect(bare.container.querySelectorAll('[data-divider="bar"]').length).toBe(1);
});
