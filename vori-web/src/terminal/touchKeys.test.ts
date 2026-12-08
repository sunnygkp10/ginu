import { describe, expect, test, vi } from 'vitest';
import {
  KEYBOARD_MIN_PX, applyCtrl, createCtrlLatch, keyboardOpen, pressStripKey, stripKeyBytes, stripPlacement, stripVisible,
} from './touchKeys';

describe('strip key bytes', () => {
  test('Esc and Tab', () => {
    expect(stripKeyBytes('esc', { appCursor: false })).toBe('\x1b');
    expect(stripKeyBytes('tab', { appCursor: false })).toBe('\t');
  });
  test('arrows in normal cursor mode are CSI', () => {
    const o = { appCursor: false };
    expect(stripKeyBytes('up', o)).toBe('\x1b[A');
    expect(stripKeyBytes('down', o)).toBe('\x1b[B');
    expect(stripKeyBytes('right', o)).toBe('\x1b[C');
    expect(stripKeyBytes('left', o)).toBe('\x1b[D');
  });
  test('arrows in application-cursor mode are SS3', () => {
    const o = { appCursor: true };
    expect(stripKeyBytes('up', o)).toBe('\x1bOA');
    expect(stripKeyBytes('down', o)).toBe('\x1bOB');
    expect(stripKeyBytes('right', o)).toBe('\x1bOC');
    expect(stripKeyBytes('left', o)).toBe('\x1bOD');
  });
  test('Ctrl + arrow is the modified form in either mode; Esc and Tab have none', () => {
    expect(stripKeyBytes('up', { appCursor: false, ctrl: true })).toBe('\x1b[1;5A');
    expect(stripKeyBytes('left', { appCursor: true, ctrl: true })).toBe('\x1b[1;5D');
    expect(stripKeyBytes('esc', { appCursor: false, ctrl: true })).toBe('\x1b');
    expect(stripKeyBytes('tab', { appCursor: false, ctrl: true })).toBe('\t');
  });
});

describe('Ctrl + character', () => {
  test('letters map to their control characters', () => {
    expect(applyCtrl('c')).toBe('\x03');
    expect(applyCtrl('d')).toBe('\x04');
    expect(applyCtrl('a')).toBe('\x01');
    expect(applyCtrl('z')).toBe('\x1a');
    expect(applyCtrl('C')).toBe('\x03');
  });
  test('punctuation forms', () => {
    expect(applyCtrl('[')).toBe('\x1b');
    expect(applyCtrl('\\')).toBe('\x1c');
    expect(applyCtrl('?')).toBe('\x7f');
    expect(applyCtrl(' ')).toBe('\x00');
  });
  test('characters with no control form, and runs, pass through', () => {
    expect(applyCtrl('5')).toBe('5');
    expect(applyCtrl('é')).toBe('é');
    expect(applyCtrl('ls')).toBe('ls');
  });
});

describe('Ctrl latch', () => {
  test('is off, latches on tap, and shows its state to subscribers', () => {
    const l = createCtrlLatch(); const seen = vi.fn(); l.subscribe(seen);
    expect(l.active).toBe(false);
    expect(pressStripKey('ctrl', l, false)).toBeNull();
    expect(l.active).toBe(true);
    expect(seen).toHaveBeenCalledTimes(1);
  });
  test('tap Ctrl then a typed letter sends the control character, once', () => {
    const l = createCtrlLatch();
    l.toggle();
    expect(l.filter('c')).toBe('\x03');
    expect(l.active).toBe(false);
    expect(l.filter('c')).toBe('c');            // one-shot: the next letter is plain
  });
  test('tapping Ctrl twice un-latches', () => {
    const l = createCtrlLatch();
    l.toggle(); l.toggle();
    expect(l.active).toBe(false);
    expect(l.filter('c')).toBe('c');
  });
  test('a strip arrow spends the latch and sends the Ctrl form', () => {
    const l = createCtrlLatch();
    l.toggle();
    expect(pressStripKey('up', l, true)).toBe('\x1b[1;5A');
    expect(l.active).toBe(false);
    expect(pressStripKey('up', l, true)).toBe('\x1bOA');
  });
  test('an unlatched filter leaves typing alone', () => {
    expect(createCtrlLatch().filter('c')).toBe('c');
  });
  test('clear drops the latch without sending', () => {
    const l = createCtrlLatch(); l.toggle(); l.clear();
    expect(l.active).toBe(false);
  });
});

describe('strip visibility', () => {
  const on = { touch: true, focused: true, keyboardOpen: true };
  test('shows only with touch, focus and the keyboard all true', () => {
    expect(stripVisible(on)).toBe(true);
    expect(stripVisible({ ...on, touch: false })).toBe(false);      // desktop
    expect(stripVisible({ ...on, focused: false })).toBe(false);
    expect(stripVisible({ ...on, keyboardOpen: false })).toBe(false);
  });
  test('never on a stopped (read-only) shell', () => {
    expect(stripVisible({ ...on, readOnly: true })).toBe(false);
  });
  test('the prediction bar alone is not the keyboard', () => {
    expect(keyboardOpen(800, 800)).toBe(false);
    expect(keyboardOpen(800, 800 - 44)).toBe(false);
    expect(keyboardOpen(800, 800 - KEYBOARD_MIN_PX)).toBe(true);
    expect(keyboardOpen(800, 450)).toBe(true);
  });
  test('sits on the visual viewport bottom and follows its offset', () => {
    expect(stripPlacement({ offsetTop: 0, offsetLeft: 0, height: 450, width: 390 }, 44)).toEqual({ top: 406, left: 0, width: 390 });
    // the page scrolled the viewport down 30px, and a prediction bar took 40px
    expect(stripPlacement({ offsetTop: 30, offsetLeft: 0, height: 410, width: 390 }, 44)).toEqual({ top: 396, left: 0, width: 390 });
  });
});
