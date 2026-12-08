import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { usePanelFind } from './usePanelFind';

function mount(html: string): HTMLElement {
  const el = document.createElement('div');
  el.innerHTML = html;
  document.body.appendChild(el);
  return el;
}
afterEach(() => { document.body.innerHTML = ''; vi.useRealTimers(); });

describe('usePanelFind', () => {
  it('counts, steps and wraps once open', () => {
    const root = mount('<p>cat dog cat</p><p>cat</p>');
    const { result } = renderHook(() => usePanelFind(root));
    expect(result.current.count).toBe(0);
    act(() => { result.current.openFind(); result.current.setQuery('cat'); });
    expect(result.current).toMatchObject({ count: 3, index: 0 });
    act(() => result.current.next());
    expect(result.current.index).toBe(1);
    act(() => { result.current.next(); result.current.next(); });
    expect(result.current.index).toBe(0);
    act(() => result.current.prev());
    expect(result.current.index).toBe(2);
  });

  it('counts nothing for one character or when closed', () => {
    const root = mount('<p>cat</p>');
    const { result } = renderHook(() => usePanelFind(root));
    act(() => { result.current.setQuery('cat'); });
    expect(result.current.count).toBe(0);
    act(() => { result.current.openFind(); result.current.setQuery('c'); });
    expect(result.current.count).toBe(0);
    act(() => result.current.closeFind());
    expect(result.current.open).toBe(false);
  });

  it('re-collects streamed text and keeps the current match', async () => {
    vi.useFakeTimers();
    const root = mount('<p id="p1">cat</p><p id="p2">cat</p>');
    const { result } = renderHook(() => usePanelFind(root));
    act(() => { result.current.openFind(); result.current.setQuery('cat'); });
    act(() => result.current.next());
    expect(result.current.index).toBe(1);
    const p = document.createElement('p');
    p.textContent = 'cat again';
    root.appendChild(p);
    await act(async () => { await vi.advanceTimersByTimeAsync(300); });
    expect(result.current).toMatchObject({ count: 3, index: 1 });
  });

  it('attaches when the root appears later and reports the landed range', () => {
    const onStep = vi.fn();
    const { result, rerender } = renderHook(({ root }: { root: Element | null }) => usePanelFind(root, { onStep }), { initialProps: { root: null as Element | null } });
    act(() => { result.current.openFind(); result.current.setQuery('cat'); });
    expect(result.current.count).toBe(0);
    rerender({ root: mount('<p>cat</p>') });
    expect(result.current.count).toBe(1);
    expect(onStep).toHaveBeenCalledTimes(1);
  });
});
