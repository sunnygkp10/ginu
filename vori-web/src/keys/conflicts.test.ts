import { describe, expect, test } from 'vitest';
import type { Platform } from './chord';
import { checkBinding, checkChord, effectiveBindings, scopesRelated, type Verdict } from './conflicts';
import { ACTIONS } from './registry';

const defaults = (p: Platform) => effectiveBindings(p, undefined).bindings;
const refusal = (v: Verdict) => (v.ok ? null : v.refusal);

describe('OS reservation', () => {
  test('Cmd+Space is refused on mac and accepted on win', () => {
    expect(refusal(checkBinding('search.global', 'Mod+Space', 'mac', defaults('mac')))).toMatchObject({ kind: 'reserved', why: 'Spotlight' });
    // Ctrl+Space is reserved on mac too (input source); on win Mod is Ctrl and Ctrl+Space is free
    expect(checkBinding('search.global', 'Mod+Space', 'win', defaults('win')).ok).toBe(true);
  });
  test('any Win-key chord is refused on Windows, and Super only warns on Linux', () => {
    expect(refusal(checkBinding('app.mute', 'Meta+Shift+KeyM', 'win', defaults('win')))).toMatchObject({ kind: 'reserved' });
    expect(refusal(checkBinding('app.mute', 'Meta+KeyJ', 'win', defaults('win')))).toMatchObject({ kind: 'reserved' });
    const linux = checkBinding('app.mute', 'Meta+KeyJ', 'linux', defaults('linux'));
    expect(linux).toEqual({ ok: true, warnings: [{ kind: 'super-key', why: expect.any(String) }] });
  });
  test('Alt+Tab, Alt+F4 and Ctrl+Alt+Del are refused on Windows; Alt+F2 and Ctrl+Alt+F3 on Linux', () => {
    for (const c of ['Alt+Tab', 'Alt+F4', 'Ctrl+Alt+Delete', 'Ctrl+Shift+Escape']) {
      expect(refusal(checkBinding('app.mute', c, 'win', defaults('win'))), c).toMatchObject({ kind: 'reserved' });
    }
    for (const c of ['Alt+F2', 'Ctrl+Alt+F3']) {
      expect(refusal(checkBinding('app.mute', c, 'linux', defaults('linux'))), c).toMatchObject({ kind: 'reserved' });
    }
  });
  test('macOS screenshot, Lock Screen and Hide chords are refused', () => {
    for (const c of ['Mod+Shift+Digit4', 'Ctrl+Meta+KeyQ', 'Mod+KeyH', 'Mod+Alt+Escape']) {
      expect(refusal(checkChord('app.mute', c, 'mac', defaults('mac'))), c).toMatchObject({ kind: 'reserved' });
    }
  });
  test('browser-reserved chords only warn, and only on a web build', () => {
    expect(checkBinding('app.mute', 'Mod+KeyT', 'mac', defaults('mac'), { web: true })).toMatchObject({ ok: true, warnings: [{ kind: 'browser-reserved' }] });
    expect(checkBinding('app.mute', 'Mod+KeyT', 'mac', defaults('mac'))).toEqual({ ok: true, warnings: [] });
  });
});

describe('Ginu conflicts', () => {
  test('a same-scope duplicate is refused, naming the other action and offering a swap', () => {
    // app.settings default is Mod+Comma (app scope); ide.rename-tab is also app scope
    expect(refusal(checkBinding('ide.rename-tab', 'Mod+Comma', 'mac', defaults('mac')))).toEqual({
      kind: 'conflict', withId: 'app.settings', withLabel: 'Open Settings', withScope: 'app', swappable: false,
    });
    expect(refusal(checkBinding('app.mute', 'Mod+KeyK', 'mac', defaults('mac')))).toMatchObject({ kind: 'conflict', withId: 'search.global', swappable: true });
  });
  test('a child/parent scope duplicate is refused', () => {
    // search.panel lives in conversation (child of app); search.global is app
    expect(refusal(checkBinding('search.panel', 'Mod+KeyK', 'mac', defaults('mac')))).toMatchObject({ kind: 'conflict', withId: 'search.global' });
    // and the other way round: global-scope mute onto a panel chord
    expect(refusal(checkBinding('app.mute', 'Mod+KeyF', 'mac', defaults('mac')))).toMatchObject({ kind: 'conflict', withId: 'search.panel' });
  });
  test('a sibling-scope duplicate is allowed', () => {
    expect(scopesRelated('conversation', 'feed')).toBe(false);
    const d = defaults('mac');
    expect(checkChord('conversation.clear', 'Escape', 'mac', d).ok).toBe(true); // same chord as overlay.close
  });
  test('an unbound action never conflicts', () => {
    const d = { ...defaults('mac'), 'search.global': null };
    expect(checkBinding('app.mute', 'Mod+KeyK', 'mac', d).ok).toBe(true);
  });
  test('Mod resolves per platform when comparing: Cmd+K on mac collides, Ctrl+K on mac does not', () => {
    expect(refusal(checkBinding('app.mute', 'Mod+KeyK', 'mac', defaults('mac')))).not.toBeNull();
    expect(checkBinding('app.mute', 'Ctrl+KeyK', 'mac', defaults('mac')).ok).toBe(true);
  });
});

describe('bare keys', () => {
  test('a bare key or Shift-only chord is refused in app and global scope', () => {
    expect(refusal(checkBinding('app.mute', 'KeyM', 'mac', defaults('mac')))).toEqual({ kind: 'bare-key' });
    expect(refusal(checkBinding('search.global', 'Shift+KeyK', 'win', defaults('win')))).toEqual({ kind: 'bare-key' });
    expect(refusal(checkBinding('ide.rename-tab', 'Alt+KeyR', 'mac', defaults('mac')))).toEqual({ kind: 'bare-key' });
  });
  test('function keys and ordinary modified chords are not bare', () => {
    expect(checkBinding('ide.rename-tab', 'F3', 'mac', defaults('mac')).ok).toBe(true);
    expect(checkBinding('ide.rename-tab', 'Alt+KeyR', 'win', defaults('win')).ok).toBe(true);
  });
  test('panel scopes may use bare keys', () => {
    expect(checkChord('search.next', 'Enter', 'mac', defaults('mac')).ok).toBe(true);
  });
});

describe('protected terminal keys', () => {
  test.each(['Ctrl+KeyC', 'Ctrl+KeyD', 'Ctrl+KeyZ', 'Ctrl+KeyL', 'Escape', 'Tab', 'Enter', 'ArrowUp', 'ArrowLeft'])('%s is refused for a terminal action', (c) => {
    expect(refusal(checkBinding('terminal.newline', c, 'linux', defaults('linux'))), c).toMatchObject({ kind: 'protected-terminal' });
  });
  test('Mod+C on Linux is Ctrl+C and so is refused; on a Mac Cmd+C is not Ctrl+C', () => {
    expect(refusal(checkBinding('terminal.paste', 'Mod+KeyC', 'linux', {}))).toMatchObject({ kind: 'protected-terminal' });
    expect(checkBinding('terminal.paste', 'Mod+KeyC', 'mac', {}).ok).toBe(true);
  });
  test('selection-gated copy keeps Ctrl+C, because with no selection it still sends ^C', () => {
    expect(checkChord('terminal.copy-selection', 'Mod+KeyC', 'linux', {}).ok).toBe(true);
  });
  test('the protection is terminal-only', () => {
    expect(checkChord('search.next', 'Enter', 'linux', {}).ok).toBe(true);
  });
});

describe('rebind rules', () => {
  test('a fixed row refuses any rebind', () => {
    expect(refusal(checkBinding('overlay.close', 'Mod+KeyW', 'mac', defaults('mac')))).toEqual({ kind: 'fixed' });
    expect(refusal(checkBinding('app.quit', 'Mod+KeyJ', 'mac', defaults('mac')))).toEqual({ kind: 'fixed' });
  });
  test('a restricted row refuses a chord outside its guard list', () => {
    expect(refusal(checkBinding('conversation.send', 'Mod+KeyJ', 'mac', defaults('mac')))).toMatchObject({ kind: 'guard' });
    expect(checkBinding('conversation.send', 'Mod+Enter', 'mac', defaults('mac')).ok).toBe(true);
  });
  test('an unknown action and a malformed chord are refused', () => {
    expect(refusal(checkBinding('app.mut', 'Mod+KeyM', 'mac', {}))).toEqual({ kind: 'unknown-action' });
    expect(refusal(checkBinding('app.mute', 'Mod+Hyper+KeyM', 'mac', {}))).toEqual({ kind: 'invalid' });
    expect(refusal(checkBinding('app.mute', '', 'mac', {}))).toEqual({ kind: 'invalid' });
  });
});

describe('effective bindings', () => {
  test('every default passes its own checks on every platform', () => {
    for (const p of ['mac', 'win', 'linux'] as const) {
      const d = defaults(p);
      for (const row of ACTIONS) {
        const chord = d[row.id];
        if (!chord) continue;
        const v = checkChord(row.id, chord, p, d);
        expect(v.ok, `${p} ${row.id} ${chord} ${JSON.stringify(v)}`).toBe(true);
      }
    }
  });
  test('an override replaces the default for its platform only', () => {
    const { bindings } = effectiveBindings('win', { 'app.mute': { win: 'Mod+Alt+KeyM', mac: 'Mod+KeyJ' } });
    expect(bindings['app.mute']).toBe('Mod+Alt+KeyM');
    expect(effectiveBindings('mac', { 'app.mute': { win: 'Mod+Alt+KeyM' } }).bindings['app.mute']).toBe('Mod+Shift+KeyM');
  });
  test('null unbinds', () => {
    expect(effectiveBindings('mac', { 'app.mute': { mac: null } }).bindings['app.mute']).toBeNull();
  });
  test('an override for an unknown id is dropped and reported, and applied to nothing', () => {
    const before = defaults('mac');
    const { bindings, dropped } = effectiveBindings('mac', { 'app.mut': { mac: 'Mod+KeyJ' } });
    expect(dropped).toEqual(['app.mut']);
    expect(bindings).toEqual(before);
  });
  test('a malformed, guard-violating or fixed-row override is dropped; the default stands', () => {
    const { bindings, dropped } = effectiveBindings('mac', {
      'app.mute': { mac: 'Hyper+KeyM' },
      'conversation.send': { mac: 'Mod+KeyJ' },
      'overlay.close': { mac: 'Mod+KeyW' },
      'app.quit': { mac: null },
    });
    expect(dropped.sort()).toEqual(['app.mute', 'app.quit', 'conversation.send', 'overlay.close']);
    expect(bindings).toEqual(defaults('mac'));
  });
  test('undefined overrides give defaults without throwing', () => {
    expect(effectiveBindings('linux', undefined).dropped).toEqual([]);
  });
});
