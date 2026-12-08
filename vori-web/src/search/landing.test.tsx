import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { FALLBACK_ATTR } from '../find/engine';
import { useConversation, useMachineChannel } from '../store/slices';
import { useLive } from '../store/live';
import { useOverlay } from '../store/overlays';
import { GONE, jumpExists, openJump } from './jump';
import { FLASH_MS, locateText, useSearchLanding } from './landing';

function page(html: string, view: 'conversation' | 'feed') {
  const el = document.createElement('div');
  el.setAttribute('data-search-root', view);
  el.innerHTML = html;
  document.body.appendChild(el);
  return el;
}
const flush = (ms = 20) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

beforeEach(() => { vi.useFakeTimers(); useLive.setState({ toasts: [] } as never); });
afterEach(() => { vi.useRealTimers(); document.body.innerHTML = ''; });

describe('locateText', () => {
  test('finds the row by the start of its text', () => {
    const root = page('<p>one</p><p>the billing migration is half done</p>', 'conversation');
    expect(locateText(root, 'the billing migration is half done')?.toString()).toBe('the billing migration is half done');
  });
  test('falls back to the first words when the rest differs', () => {
    const root = page('<p>the billing migration is half done; tokens next</p>', 'conversation');
    expect(locateText(root, 'the billing migration is not-the-same-tail')?.toString()).toBe('the billing migration is');
  });
  test('nothing for text that is not there', () => {
    expect(locateText(page('<p>x</p>', 'feed'), 'absent text here')).toBeNull();
  });
});

describe('useSearchLanding', () => {
  test('makes the view visible, scrolls to the row, lights it, then lets it go', async () => {
    const root = page('<p id="row">✔ [a] finished</p>', 'feed');
    const row = root.querySelector('#row') as HTMLElement & { scrollIntoView: (o?: object) => void };
    const scroll = vi.fn();
    row.scrollIntoView = scroll;
    const ensureVisible = vi.fn(); const done = vi.fn();
    renderHook(() => useSearchLanding('feed', '✔ [a] finished', { ensureVisible, done }));
    await flush();
    expect(ensureVisible).toHaveBeenCalledWith('feed');
    expect(scroll).toHaveBeenCalledWith(expect.objectContaining({ block: 'center' }));
    expect(row).toHaveAttribute(FALLBACK_ATTR); // no Highlight API here: the outline marker
    expect(done).toHaveBeenCalledTimes(1);
    await flush(FLASH_MS + 10);
    expect(row).not.toHaveAttribute(FALLBACK_ATTR);
  });

  test('keeps looking while the feed mounts, then lands', async () => {
    renderHook(() => useSearchLanding('feed', 'late row here', { ensureVisible: vi.fn(), done: vi.fn() }));
    await flush(120);
    const root = page('<p>late row here</p>', 'feed');
    await flush(120);
    expect(root.querySelector('p')).toHaveAttribute(FALLBACK_ATTR);
  });

  test('a row that is not in the page after all is a toast, and the params are cleared', async () => {
    page('<p>something else</p>', 'conversation');
    const done = vi.fn();
    renderHook(() => useSearchLanding('conversation', 'gone line here', { ensureVisible: vi.fn(), done }));
    await flush(1000);
    expect(useLive.getState().toasts.map((t) => t.text)).toEqual([GONE]);
    expect(done).toHaveBeenCalledTimes(1);
  });

  test('clearing the params does not put the light out', async () => {
    const root = page('<p>keep me lit</p>', 'conversation');
    const { rerender } = renderHook(({ v, t }: { v: string | null; t: string | null }) => useSearchLanding(v, t, { ensureVisible: vi.fn(), done: vi.fn() }),
      { initialProps: { v: 'conversation', t: 'keep me lit' } as { v: string | null; t: string | null } });
    await flush();
    expect(root.querySelector('p')).toHaveAttribute(FALLBACK_ATTR);
    rerender({ v: null, t: null });
    expect(root.querySelector('p')).toHaveAttribute(FALLBACK_ATTR);
  });

  test('no view, or an unknown one, does nothing', async () => {
    const ensureVisible = vi.fn();
    renderHook(() => useSearchLanding(null, null, { ensureVisible, done: vi.fn() }));
    renderHook(() => useSearchLanding('elsewhere', 'x y z', { ensureVisible, done: vi.fn() }));
    await flush(500);
    expect(ensureVisible).not.toHaveBeenCalled();
  });
});

describe('jumpExists', () => {
  test('a live line or feed row that rolled off is gone; everything else is assumed there', () => {
    act(() => {
      useConversation.getState().apply({ lines: [{ kind: 'you', text: 'hello   there friend' }], pending: [], speaking: {}, partial: '', turn_active: false, turn_tools: [], turn_count: 0 } as never, 1);
      useMachineChannel.getState().apply({ lines: [{ kind: 'tool', text: '✔ [a] finished' }], cursor: 0, pause_at: 0 }, 1);
    });
    expect(jumpExists({ route: '/', params: { view: 'conversation', text: 'hello there friend' } })).toBe(true);
    expect(jumpExists({ route: '/', params: { view: 'conversation', text: 'long gone' } })).toBe(false);
    expect(jumpExists({ route: '/', params: { view: 'feed', text: '✔ [a] finished' } })).toBe(true);
    expect(jumpExists({ route: '/', params: { view: 'feed', text: 'rolled off' } })).toBe(false);
    expect(jumpExists({ route: '/memory', params: { note: 'x' } })).toBe(true);
  });
});

describe('openJump', () => {
  test('a closed run opens in the log overlay by its run id and does not navigate', () => {
    const navigate = vi.fn();
    openJump({ route: '/agents', params: { log: 'auth@1' } }, navigate);
    expect(useOverlay.getState().logRunId).toBe('auth@1');
    expect(navigate).not.toHaveBeenCalled();
    useOverlay.getState().closeLog();
  });
  test('a live task and a project go by route; History by label', () => {
    const navigate = vi.fn();
    openJump({ route: '/tasks', params: { task: 'the auth one' } }, navigate);
    openJump({ route: '/work/projects/plan', params: {} }, navigate);
    openJump({ route: '/tasks', params: { tab: 'history', task: 'remind me' } }, navigate);
    expect(navigate.mock.calls.map((c) => c[0])).toEqual(['/tasks?task=the+auth+one', '/work/projects/plan', '/tasks?tab=history&task=remind+me']);
  });
});
