/**
 * The strip's show/hide logic against a faked visual viewport: it appears only
 * for a touch device with the terminal focused and the keyboard up, follows the
 * viewport when it resizes (the prediction bar), and goes when the keyboard does.
 */
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { useRef } from 'react';
import { KeyStrip, STRIP_HEIGHT, useKeyStrip } from './KeyStrip';
import { createCtrlLatch } from './touchKeys';

class FakeViewport extends EventTarget {
  height = 800; width = 390; offsetTop = 0; offsetLeft = 0;
  set(h: number, top = 0) { this.height = h; this.offsetTop = top; this.dispatchEvent(new Event('resize')); }
}

let vv: FakeViewport;
function setup(coarse: boolean) {
  vv = new FakeViewport();
  Object.defineProperty(window, 'visualViewport', { value: vv, configurable: true });
  Object.defineProperty(window, 'innerHeight', { value: 800, configurable: true });
  window.matchMedia = ((q: string) => ({
    matches: coarse && q.includes('coarse'), media: q, addEventListener() {}, removeEventListener() {},
    addListener() {}, removeListener() {}, onchange: null, dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
}

function Harness({ readOnly = false }: { readOnly?: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const s = useKeyStrip(ref, readOnly);
  return <div ref={ref} data-key-scope="terminal"><textarea aria-label="term" />
    {s.visible && s.placement && <KeyStrip placement={s.placement} latch={createCtrlLatch()} onKey={() => {}} />}
  </div>;
}
const strip = () => document.querySelector('[data-key-strip]') as HTMLElement | null;
const focusTerm = () => act(() => { screen.getByLabelText('term').focus(); });

beforeEach(() => { vi.restoreAllMocks(); });
afterEach(() => { Object.defineProperty(window, 'visualViewport', { value: undefined, configurable: true }); });

describe('key strip visibility', () => {
  test('hidden until the keyboard opens, then pinned above it', () => {
    setup(true);
    render(<Harness />);
    focusTerm();
    expect(strip()).toBeNull();                       // focused, keyboard not up
    act(() => vv.set(450));
    expect(strip()).not.toBeNull();
    expect(strip()!.style.top).toBe(`${450 - STRIP_HEIGHT}px`);
  });
  test('follows the viewport when the prediction bar shrinks it, and when it scrolls', () => {
    setup(true);
    render(<Harness />);
    focusTerm(); act(() => vv.set(450));
    act(() => vv.set(410, 20));
    expect(strip()!.style.top).toBe(`${20 + 410 - STRIP_HEIGHT}px`);
  });
  test('goes when the keyboard closes', () => {
    setup(true);
    render(<Harness />);
    focusTerm(); act(() => vv.set(450));
    act(() => vv.set(800));
    expect(strip()).toBeNull();
  });
  test('goes when the terminal loses focus', () => {
    setup(true);
    render(<Harness />);
    focusTerm(); act(() => vv.set(450));
    act(() => { fireEvent.focusOut(screen.getByLabelText('term'), { relatedTarget: null }); });
    expect(strip()).toBeNull();
  });
  test('never on a device whose pointer is not a finger (desktop)', () => {
    setup(false);
    render(<Harness />);
    focusTerm(); act(() => vv.set(450));
    expect(strip()).toBeNull();
  });
  test('never over a read-only (stopped) shell', () => {
    setup(true);
    render(<Harness readOnly />);
    focusTerm(); act(() => vv.set(450));
    expect(strip()).toBeNull();
  });
});

describe('key strip buttons', () => {
  test('a press reports the key and does not take focus from the terminal', () => {
    const onKey = vi.fn(); const latch = createCtrlLatch();
    render(<KeyStrip placement={{ top: 0, left: 0, width: 390 }} latch={latch} onKey={onKey} />);
    const esc = screen.getByLabelText('Escape');
    const down = new MouseEvent('mousedown', { bubbles: true, cancelable: true });
    esc.dispatchEvent(down);
    expect(down.defaultPrevented).toBe(true);
    fireEvent.pointerDown(esc);
    expect(onKey).toHaveBeenCalledWith('esc');
  });
  test('Ctrl shows its latched state', () => {
    const latch = createCtrlLatch();
    render(<KeyStrip placement={{ top: 0, left: 0, width: 390 }} latch={latch} onKey={() => {}} />);
    expect(screen.getByLabelText('Control')).toHaveAttribute('aria-pressed', 'false');
    act(() => latch.toggle());
    expect(screen.getByLabelText('Control')).toHaveAttribute('aria-pressed', 'true');
  });
});
