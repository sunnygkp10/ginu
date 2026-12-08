import { afterEach, describe, expect, test, vi } from 'vitest';
import { bindTerminalTouch, TAP_MAX_MS } from './touchGestures';

function rig(mouse = 'none') {
  document.body.innerHTML = '<div id="h"><div class="xterm-screen"></div></div>';
  const host = document.getElementById('h')!;
  const screen = host.querySelector('.xterm-screen') as HTMLElement;
  const term = { focus: vi.fn(), modes: { mouseTrackingMode: mouse } };
  let t = 0;
  const off = bindTerminalTouch(host, term, { now: () => t, wheelTarget: () => screen });
  const wheels: WheelEvent[] = [];
  screen.addEventListener('wheel', (e) => wheels.push(e as WheelEvent));
  const fire = (type: string, pts: [number, number][]) => {
    const e = new Event(type, { bubbles: true, cancelable: true }) as Event & { touches: unknown; changedTouches: unknown };
    const list = pts.map(([clientX, clientY]) => ({ clientX, clientY }));
    e.touches = type === 'touchend' ? [] : list; e.changedTouches = list;
    screen.dispatchEvent(e);
    return e;
  };
  return { term, wheels, fire, advance: (ms: number) => { t += ms; }, off };
}
afterEach(() => { document.body.innerHTML = ''; });

describe('terminal touch', () => {
  test('a tap focuses the terminal', () => {
    const r = rig();
    r.fire('touchstart', [[50, 50]]); r.fire('touchend', []);
    expect(r.term.focus).toHaveBeenCalledTimes(1);
  });
  test('a tap sees the touch even when xterm stops propagation (capture phase)', () => {
    const r = rig();
    document.querySelector('.xterm-screen')!.addEventListener('touchstart', (e) => e.stopPropagation());
    r.fire('touchstart', [[50, 50]]); r.fire('touchend', []);
    expect(r.term.focus).toHaveBeenCalledTimes(1);
  });
  test('a swipe is not a tap', () => {
    const r = rig();
    r.fire('touchstart', [[50, 50]]); r.fire('touchmove', [[50, 90]]); r.fire('touchend', []);
    expect(r.term.focus).not.toHaveBeenCalled();
  });
  test('a long press is not a tap', () => {
    const r = rig();
    r.fire('touchstart', [[50, 50]]); r.advance(TAP_MAX_MS + 1); r.fire('touchend', []);
    expect(r.term.focus).not.toHaveBeenCalled();
  });
  test('a tap injects no wheel events', () => {
    const r = rig('x10');
    r.fire('touchstart', [[50, 50]]); r.fire('touchend', []);
    expect(r.wheels).toHaveLength(0);
  });
  test('without mouse reporting a swipe is left to xterm: no wheel from us', () => {
    const r = rig('none');
    r.fire('touchstart', [[50, 50]]); r.fire('touchmove', [[50, 120]]);
    expect(r.wheels).toHaveLength(0);
  });
  test('with mouse reporting a swipe becomes wheel events, finger down = wheel up', () => {
    const r = rig('any');
    r.fire('touchstart', [[50, 50]]);
    const e = r.fire('touchmove', [[50, 80]]);
    r.fire('touchmove', [[50, 70]]);
    expect(r.wheels.map((w) => w.deltaY)).toEqual([-30, 10]);
    expect(e.defaultPrevented).toBe(true);
  });
  test('after unbinding nothing is handled', () => {
    const r = rig();
    r.off();
    r.fire('touchstart', [[50, 50]]); r.fire('touchend', []);
    expect(r.term.focus).not.toHaveBeenCalled();
  });
});
