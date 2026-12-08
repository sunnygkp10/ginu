import { act, fireEvent, render, renderHook, screen } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { OrientationControl } from './OrientationControl';
import { loadOrientation, parseOrientation, saveOrientation, useOrientation } from './orientation';
import { layoutWorkflow } from './layout';

let desktop = true;
vi.mock('../../app/useBreakpoint', () => ({ useIsDesktop: () => desktop }));

beforeEach(() => { desktop = true; localStorage.clear(); });

const def = {
  start: 'a', steps: [
    { id: 'a', kind: 'notify', message: 'x', next: 'b' },
    { id: 'b', kind: 'notify', message: 'y' },
  ],
} as never;

describe('orientation', () => {
  test('anything but LR reads as top-to-bottom', () => {
    expect(parseOrientation('LR')).toBe('LR');
    expect(parseOrientation('TB')).toBe('TB');
    expect(parseOrientation('sideways')).toBe('TB');
    expect(parseOrientation(null)).toBe('TB');
  });
  test('the choice is remembered on this device, one for every workflow', () => {
    expect(loadOrientation()).toBe('TB');
    saveOrientation('LR');
    expect(loadOrientation()).toBe('LR');
    const { result } = renderHook(() => useOrientation());
    expect(result.current.direction).toBe('LR');
    act(() => result.current.set('TB'));
    expect(localStorage.getItem('vori.workflow.orientation')).toBe('TB');
  });
  test('a phone draws top-to-bottom whatever is stored, and offers no control', () => {
    saveOrientation('LR');
    desktop = false;
    const { result } = renderHook(() => useOrientation());
    expect(result.current.direction).toBe('TB');
    expect(result.current.adjustable).toBe(false);
    expect(result.current.choice).toBe('LR');
  });
  test('the direction changes the layout: left-to-right puts the second step to the right', () => {
    const tb = layoutWorkflow(def, { direction: 'TB' }).nodes;
    const lr = layoutWorkflow(def, { direction: 'LR' }).nodes;
    expect(tb[1].y).toBeGreaterThan(tb[0].y);
    expect(lr[1].x).toBeGreaterThan(lr[0].x);
  });
});

describe('OrientationControl', () => {
  test('one group, two segments, the current one pressed; clicking the other changes it', () => {
    const on = vi.fn();
    render(<OrientationControl value="TB" onChange={on} />);
    expect(screen.getByRole('button', { name: /Vertical layout/ }).getAttribute('aria-pressed')).toBe('true');
    expect(screen.getByRole('button', { name: /Horizontal layout/ }).getAttribute('aria-pressed')).toBe('false');
    fireEvent.click(screen.getByRole('button', { name: /Horizontal layout/ }));
    expect(on).toHaveBeenCalledWith('LR');
  });
});
