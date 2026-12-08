/**
 * The GPU row appears only when the backend sends a number: absent (an old
 * backend) and null (unreadable here) both hide it — never a 0.
 */

import { act, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { useSession } from '../store/slices';
import { Vitals } from './Vitals';

const set = (patch: Record<string, unknown>) =>
  act(() => useSession.setState((s) => ({ data: { ...s.data, cpu_pct: 12, mem_pct: 40, ...patch } })));

afterEach(() => {
  act(() => useSession.setState((s) => ({ data: { ...s.data, gpu_pct: undefined } })));
});

describe('Vitals gpu row', () => {
  it('shows the value to a whole percent beside cpu and mem when present', () => {
    set({ gpu_pct: 96.4 });
    render(<Vitals />);
    expect(screen.getByText('gpu')).toBeTruthy();
    expect(screen.getByText('96%')).toBeTruthy();
    expect(screen.getByText('cpu')).toBeTruthy();
    expect(screen.getByText('mem')).toBeTruthy();
  });

  it('shows a real 0% (idle is a reading, not a gap)', () => {
    set({ gpu_pct: 0 });
    render(<Vitals />);
    expect(screen.getByText('gpu')).toBeTruthy();
  });

  it('hides the row when the backend never sends it', () => {
    set({});
    render(<Vitals />);
    expect(screen.queryByText('gpu')).toBeNull();
    expect(screen.getByText('cpu')).toBeTruthy();
  });

  it('hides the row when the value is null, and when it goes null later', () => {
    set({ gpu_pct: 55 });
    render(<Vitals />);
    expect(screen.getByText('gpu')).toBeTruthy();
    set({ gpu_pct: null });
    expect(screen.queryByText('gpu')).toBeNull();
    expect(screen.queryByText('55%')).toBeNull();
  });
});

describe('Vitals tile', () => {
  it('is a raised sheet', () => {
    set({});
    const { container } = render(<Vitals />);
    expect(container.querySelector('[data-sheet="raised"]')).not.toBeNull();
  });
});
