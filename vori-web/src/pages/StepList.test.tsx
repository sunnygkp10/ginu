import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, test, vi } from 'vitest';
import { StepList, formatTime } from './StepList';

const rows = (n: number) => Array.from({ length: n }, (_, i) => ({ label: `Step ${i + 1}`, time: i * 65 }));
const buttons = () => screen.getAllByRole('button') as HTMLButtonElement[];

describe('StepList', () => {
  test.each([1, 5, 30])('renders %i rows', (n) => {
    render(<StepList steps={rows(n)} onPick={() => {}} />);
    expect(buttons()).toHaveLength(n);
  });

  test('the current row, and only it, has aria-current', () => {
    render(<StepList steps={rows(5)} current={2} onPick={() => {}} />);
    const cur = buttons().filter((b) => b.getAttribute('aria-current'));
    expect(cur).toHaveLength(1);
    expect(cur[0].textContent).toContain('Step 3');
  });

  test('a tap calls onPick with the row index', () => {
    const onPick = vi.fn();
    render(<StepList steps={rows(5)} onPick={onPick} />);
    fireEvent.click(buttons()[3]);
    expect(onPick).toHaveBeenCalledExactlyOnceWith(3);
  });

  test('roving focus: one tab stop, arrows, Home and End move it', () => {
    render(<StepList steps={rows(5)} current={1} onPick={() => {}} />);
    const b = buttons();
    expect(b.filter((x) => x.tabIndex === 0)).toEqual([b[1]]);
    b[1].focus();
    fireEvent.keyDown(b[1], { key: 'ArrowDown' });
    expect(document.activeElement).toBe(b[2]);
    fireEvent.keyDown(b[2], { key: 'ArrowUp' });
    fireEvent.keyDown(b[1], { key: 'ArrowUp' });
    expect(document.activeElement).toBe(b[0]);
    fireEvent.keyDown(b[0], { key: 'ArrowUp' });
    expect(document.activeElement).toBe(b[0]);
    fireEvent.keyDown(b[0], { key: 'End' });
    expect(document.activeElement).toBe(b[4]);
    fireEvent.keyDown(b[4], { key: 'ArrowDown' });
    expect(document.activeElement).toBe(b[4]);
    fireEvent.keyDown(b[4], { key: 'Home' });
    expect(document.activeElement).toBe(b[0]);
  });

  test('with nothing current the first row is the tab stop', () => {
    render(<StepList steps={rows(3)} onPick={() => {}} />);
    expect(buttons().map((x) => x.tabIndex)).toEqual([0, -1, -1]);
  });

  test('a row is at least 44 px tall (min-h-11) at any width', () => {
    render(<StepList steps={rows(2)} onPick={() => {}} />);
    for (const b of buttons()) expect(b.className).toContain('min-h-11');
  });

  test('the time column shows only when asked', () => {
    const { rerender } = render(<StepList steps={rows(3)} onPick={() => {}} />);
    expect(screen.queryByText('1:05')).toBeNull();
    rerender(<StepList steps={rows(3)} showTime onPick={() => {}} />);
    expect(screen.getByText('1:05')).toBeTruthy();
    expect(screen.getByText('2:10')).toBeTruthy();
  });

  test('formatTime', () => {
    expect(formatTime(0)).toBe('0:00');
    expect(formatTime(9.9)).toBe('0:09');
    expect(formatTime(3725)).toBe('1:02:05');
    expect(formatTime(NaN)).toBe('0:00');
  });
});
