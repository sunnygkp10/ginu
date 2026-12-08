/**
 * `useDeclareWants`: a route sequence becomes `connection.setWant` calls,
 * with the 10 s linger, the mounted terminals, and the hidden-page shrink.
 * What the wire does with them (gating on `scoped`) is wantSender.test.ts's.
 */
import { act, render } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { useDeclareWants } from './nav';
import { connection } from '../connection/connection';
import { termRegister, termReset } from '../store/agentTerm';
import { useSearchUi } from '../search/searchUi';
import { useWiredStore } from '../store/wired';

vi.mock('../connection/connection', () => ({
  connection: { setView: vi.fn(), setWant: vi.fn() },
}));

let navigate: ReturnType<typeof useNavigate>;
function Harness() {
  navigate = useNavigate();
  useDeclareWants();
  return null;
}
const mount = (path: string) => render(
  <MemoryRouter initialEntries={[path]}>
    <Routes><Route path="*" element={<Harness />} /></Routes>
  </MemoryRouter>,
);
const last = () => vi.mocked(connection.setWant).mock.lastCall![0];

beforeEach(() => {
  vi.useFakeTimers();
  termReset();
  Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true });
});
afterEach(() => { vi.useRealTimers(); vi.mocked(connection.setWant).mockReset(); });

describe('useDeclareWants', () => {
  test('Home wants nothing beyond always-on', () => {
    mount('/');
    expect(last()).toEqual({ slices: [], tails: [], visible: true });
  });

  test('Tasks wants agents; leaving it keeps it 10 s and then drops it', () => {
    mount('/tasks');
    expect(last().slices).toEqual(['agents']);
    act(() => { navigate('/'); });
    expect(last().slices).toEqual(['agents']);
    act(() => { vi.advanceTimersByTime(9_000); });
    expect(last().slices).toEqual(['agents']);
    act(() => { vi.advanceTimersByTime(1_100); });
    expect(last().slices).toEqual([]);
  });

  test('Tasks → Work → back: each screen names its own slice', () => {
    mount('/tasks');
    act(() => { navigate('/work/projects'); });
    expect(last().slices).toEqual(['agents', 'projects']);
    act(() => { vi.advanceTimersByTime(11_000); });
    expect(last().slices).toEqual(['projects']);
  });

  test('mounted terminals become tails, focus first; a released one lingers as prefetch', () => {
    mount('/agents');
    let p!: () => void;
    act(() => { p = termRegister('n1', 'prefetch'); termRegister('f1', 'focus'); });
    expect(last().tails).toEqual([{ label: 'f1', prio: 'focus' }, { label: 'n1', prio: 'prefetch' }]);
    act(() => p());
    expect(last().tails).toEqual([{ label: 'f1', prio: 'focus' }, { label: 'n1', prio: 'prefetch' }]);
    act(() => { vi.advanceTimersByTime(10_100); });
    expect(last().tails).toEqual([{ label: 'f1', prio: 'focus' }]);
  });

  test('a hidden page drops its tails and says so; visible again re-sends the full set', () => {
    mount('/tasks');
    act(() => { termRegister('f1', 'focus'); });
    expect(last().tails).toHaveLength(1);
    Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true });
    act(() => { document.dispatchEvent(new Event('visibilitychange')); });
    expect(last()).toEqual({ slices: ['agents'], tails: [], visible: false });
    Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true });
    act(() => { document.dispatchEvent(new Event('visibilitychange')); });
    expect(last()).toEqual({ slices: ['agents'], tails: [{ label: 'f1', prio: 'focus' }], visible: true });
  });

  test('an open search dialog wants projects, which it searches in the page', () => {
    mount('/');
    expect(last().slices).toEqual([]);
    act(() => useSearchUi.setState({ open: true }));
    expect(last().slices).toEqual(['projects']);
    act(() => useSearchUi.setState({ open: false }));
    act(() => { vi.advanceTimersByTime(10_100); });
    expect(last().slices).toEqual([]);
  });

  describe('the tasks board', () => {
    afterEach(() => useWiredStore.setState({ queries: null }));

    test('wants the agents slice, until the server pages the board', () => {
      mount('/tasks');
      expect(last().slices).toEqual(['agents']);
    });

    test('a server serving tasks.page: the board wants no slice, the Backlog tab still does', () => {
      useWiredStore.setState({ queries: new Set(['tasks.page']) });
      mount('/tasks');
      expect(last().slices).toEqual([]);
      act(() => { navigate('/tasks?tab=backlog'); });
      expect(last().slices).toEqual(['agents']);
      act(() => { navigate('/tasks?tab=history'); });
      act(() => { vi.advanceTimersByTime(10_100); });
      expect(last().slices).toEqual([]);
    });
  });
});
