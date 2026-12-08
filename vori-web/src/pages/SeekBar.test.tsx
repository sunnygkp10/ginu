import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, test, vi } from 'vitest';
import { SeekBar, chapterAt } from './SeekBar';
import { chapterFixtures } from './playerFixtures';

function mount(onSeek = vi.fn(), t = 10) {
  render(<SeekBar t={t} duration={120} chapters={chapterFixtures} onSeek={onSeek} />);
  const track = screen.getByTestId('seek-track');
  track.getBoundingClientRect = () => ({ left: 0, width: 1200, top: 0, height: 44, right: 1200, bottom: 44, x: 0, y: 0, toJSON() {} });
  return { track, onSeek };
}

describe('SeekBar', () => {
  test('a tick per chapter, at the right place', () => {
    mount();
    const ticks = screen.getAllByTestId('seek-tick');
    expect(ticks).toHaveLength(3);
    expect(ticks[1].style.left).toBe('25%');
  });

  test('a drag previews locally and sends exactly one seek on release', () => {
    const { track, onSeek } = mount();
    fireEvent.pointerDown(track, { clientX: 100, pointerId: 1 });
    fireEvent.pointerMove(track, { clientX: 400, pointerId: 1 });
    fireEvent.pointerMove(track, { clientX: 600, pointerId: 1 });
    expect(onSeek).not.toHaveBeenCalled();
    expect(screen.getByTestId('seek-fill').style.width).toBe('50%');
    fireEvent.pointerUp(track, { clientX: 600, pointerId: 1 });
    expect(onSeek).toHaveBeenCalledTimes(1);
    expect(onSeek).toHaveBeenCalledWith(60);
  });

  test('hover and drag name the chapter under the pointer', () => {
    const { track } = mount();
    fireEvent.pointerMove(track, { clientX: 450 });      // 45 s, in "How it works"
    expect(screen.getByTestId('seek-tip').textContent).toContain('How it works');
    fireEvent.pointerLeave(track);
    expect(screen.queryByTestId('seek-tip')).toBeNull();
  });

  test('keyboard steps send one seek per press, clamped', () => {
    const { track, onSeek } = mount(vi.fn(), 2);
    fireEvent.keyDown(track, { key: 'ArrowLeft' });
    expect(onSeek).toHaveBeenLastCalledWith(0);
    fireEvent.keyDown(track, { key: 'ArrowRight' });
    expect(onSeek).toHaveBeenLastCalledWith(7);
    expect(onSeek).toHaveBeenCalledTimes(2);
  });

  test('chapterAt', () => {
    expect(chapterAt(chapterFixtures, 45)?.id).toBe('how');
    expect(chapterAt([{ id: 'x', title: 'X', start: 10 }], 5)).toBeNull();
  });
});
