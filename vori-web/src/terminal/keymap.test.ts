import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Platform } from '../keys/chord';
import { checkBinding } from '../keys/conflicts';
import { createDispatcher } from '../keys/dispatch';
import { bindTerminalKeys, NEWLINE_BYTES, shimKeyEvent } from './keymap';

/**
 * A terminal on a platform: a host element with a textarea (xterm's), the five
 * actions bound to it, and `press` returning what xterm would be told
 * (`handled === false` means a terminal action took the key).
 */
function rig(selection = '', platform: Platform = 'linux') {
  document.body.innerHTML = '<div id="host"><textarea id="ta"></textarea></div><textarea id="elsewhere"></textarea>';
  const host = document.getElementById('host')!;
  const d = createDispatcher(platform);
  const copy = vi.fn(); const send = vi.fn();
  const unbind = bindTerminalKeys({ host: () => host, send, getSelection: () => selection, copy }, d);
  const press = (init: KeyboardEventInit & { key: string }, where = 'ta') => {
    const e = new KeyboardEvent('keydown', { cancelable: true, bubbles: true, ...init });
    let handled = true;
    document.getElementById(where)!.addEventListener('keydown', (ev) => { handled = shimKeyEvent(ev as KeyboardEvent, d); }, { once: true });
    document.getElementById(where)!.dispatchEvent(e);
    return { handled, e };
  };
  return { d, copy, send, press, unbind };
}
const C = { key: 'c', code: 'KeyC' };
const V = { key: 'v', code: 'KeyV' };

afterEach(() => { document.body.innerHTML = ''; });

describe('clipboard keys (Windows and Linux)', () => {
  test('Ctrl+C with a selection copies and is swallowed', () => {
    const { press, copy } = rig('hello');
    const { handled, e } = press({ ...C, ctrlKey: true });
    expect(handled).toBe(false);
    expect(copy).toHaveBeenCalledWith('hello');
    expect(e.defaultPrevented).toBe(true);
  });
  test('Ctrl+C with no selection is left to xterm, which sends SIGINT', () => {
    const { press, copy } = rig('');
    const { handled, e } = press({ ...C, ctrlKey: true });
    expect(handled).toBe(true);
    expect(copy).not.toHaveBeenCalled();
    expect(e.defaultPrevented).toBe(false);
  });
  test('Ctrl+Shift+C copies a selection; with none it copies nothing and sends no ^C', () => {
    const a = rig('x');
    expect(a.press({ key: 'C', code: 'KeyC', ctrlKey: true, shiftKey: true }).handled).toBe(false);
    expect(a.copy).toHaveBeenCalledWith('x');
    const b = rig('');
    const { handled, e } = b.press({ key: 'C', code: 'KeyC', ctrlKey: true, shiftKey: true });
    expect(handled).toBe(false);
    expect(b.copy).not.toHaveBeenCalled();
    expect(e.defaultPrevented).toBe(true);
  });
  test.each([{ shiftKey: false }, { shiftKey: true }])('Ctrl+V pastes natively %o', (m) => {
    const { press, send } = rig('');
    const { handled, e } = press({ key: m.shiftKey ? 'V' : 'v', code: 'KeyV', ctrlKey: true, ...m });
    expect(handled).toBe(false);
    expect(send).not.toHaveBeenCalled();
    expect(e.defaultPrevented).toBe(false); // the browser's paste event must still fire
  });
  test('other Ctrl combos and Alt/Meta variants are not claimed', () => {
    const { press, copy } = rig('hello');
    for (const init of [
      { key: 'd', code: 'KeyD', ctrlKey: true },
      { key: 'c', code: 'KeyC', ctrlKey: true, altKey: true },
      { key: 'c', code: 'KeyC', metaKey: true },
      { ...C },
    ]) expect(press(init).handled).toBe(true);
    expect(copy).not.toHaveBeenCalled();
  });
});

describe('macOS has no default clipboard keys (Refusal side)', () => {
  test('Ctrl+C with a selection is still ^C, Ctrl+V and Cmd+C/V untouched', () => {
    const { press, copy } = rig('hello', 'mac');
    for (const init of [{ ...C, ctrlKey: true }, { ...V, ctrlKey: true }, { ...C, metaKey: true }, { ...V, metaKey: true }]) {
      const { handled, e } = press(init);
      expect(handled).toBe(true); expect(e.defaultPrevented).toBe(false);
    }
    expect(copy).not.toHaveBeenCalled();
  });
  test('Shift+Enter still maps on a Mac', () => {
    const { press, send } = rig('', 'mac');
    expect(press({ key: 'Enter', code: 'Enter', shiftKey: true }).handled).toBe(false);
    expect(send).toHaveBeenCalledWith(NEWLINE_BYTES);
  });
});

describe('newline', () => {
  test('Shift+Enter sends ESC CR and is cancelled so no real newline follows', () => {
    const { press, send } = rig('hello');
    const { handled, e } = press({ key: 'Enter', code: 'Enter', shiftKey: true });
    expect(handled).toBe(false);
    expect(send).toHaveBeenCalledWith(new Uint8Array([0x1b, 0x0d]));
    expect(e.defaultPrevented).toBe(true);
  });
  test('plain Enter, Ctrl+Enter and keyup are not claimed', () => {
    const { press, send, d } = rig('');
    // keyup of the very chord that sends on keydown, fired inside the host
    let up: boolean | null = null;
    document.getElementById('ta')!.addEventListener('keyup', (ev) => { up = shimKeyEvent(ev as KeyboardEvent, d); });
    document.getElementById('ta')!.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', code: 'Enter', shiftKey: true, bubbles: true }));
    expect(up).toBe(true);
    expect(press({ key: 'Enter', code: 'Enter' }).handled).toBe(true);
    expect(press({ key: 'Enter', code: 'Enter', ctrlKey: true }).handled).toBe(true);
    expect(send).not.toHaveBeenCalled();
  });
});

describe('the registry governs these keys', () => {
  test('with the action unbound the key reaches the PTY', () => {
    const { d, press, send } = rig('');
    d.setBindings({ ...d.getBindings(), 'terminal.newline': null });
    const { handled, e } = press({ key: 'Enter', code: 'Enter', shiftKey: true });
    expect(handled).toBe(true); expect(e.defaultPrevented).toBe(false);
    expect(send).not.toHaveBeenCalled();
  });
  test('a rebound action takes the new chord and releases the old one', () => {
    const { d, press, send } = rig('');
    expect(d.applyOverrides({ 'terminal.newline': { linux: 'Alt+Enter' } })).toEqual([]);
    expect(press({ key: 'Enter', code: 'Enter', shiftKey: true }).handled).toBe(true);
    expect(press({ key: 'Enter', code: 'Enter', altKey: true }).handled).toBe(false);
    expect(send).toHaveBeenCalledOnce();
  });
  test('the editor refuses to bind a terminal action to a protected shell key', () => {
    const { d } = rig('');
    const verdict = checkBinding('terminal.newline', 'Ctrl+KeyD', 'linux', d.getBindings());
    expect(verdict).toEqual({ ok: false, refusal: { kind: 'protected-terminal', why: 'Ctrl+KeyD' } });
  });
  test('a key pressed outside the terminal host is never ours', () => {
    const { press, send } = rig('hello');
    expect(press({ key: 'Enter', code: 'Enter', shiftKey: true }, 'elsewhere').handled).toBe(true);
    expect(send).not.toHaveBeenCalled();
  });
  test('after unbind the terminal claims nothing', () => {
    const { press, send, unbind } = rig('hello');
    unbind();
    expect(press({ key: 'Enter', code: 'Enter', shiftKey: true }).handled).toBe(true);
    expect(send).not.toHaveBeenCalled();
  });
  test('panel search is not claimed here: Ctrl+F reaches the PTY (decision D5)', () => {
    const { press } = rig('');
    expect(press({ key: 'f', code: 'KeyF', ctrlKey: true }).handled).toBe(true);
  });
});
