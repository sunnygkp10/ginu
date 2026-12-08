import { describe, expect, test } from 'vitest';
import {
  chordFromEvent, displayChord, formatChord, normalizeChord, parseChord, resolveChord,
} from './chord';
import { ACTIONS, DEFAULT_IDS, defaultChord, defaultResolved, defineRegistry, getAction, listedActions } from './registry';
import defaults from './defaults.json';

const PLATFORMS = ['mac', 'win', 'linux'] as const;

describe('registry', () => {
  test('every action has a default for each platform, or an explicit null', () => {
    for (const row of ACTIONS) {
      const entry = (defaults as Record<string, Record<string, string | null>>)[row.id];
      expect(entry, row.id).toBeDefined();
      for (const p of PLATFORMS) {
        expect(p in entry, `${row.id}/${p}`).toBe(true);
        const v = entry[p];
        expect(v === null || normalizeChord(v) !== null, `${row.id}/${p}`).toBe(true);
      }
    }
  });
  test('defaults.json names no action the registry lacks', () => {
    expect([...DEFAULT_IDS].sort()).toEqual(ACTIONS.map((a) => a.id).sort());
  });
  test('a duplicate id throws at definition', () => {
    const row = ACTIONS[0];
    expect(() => defineRegistry([row, { ...row }])).toThrow(/duplicate action id/);
  });
  test('the shipped table has no duplicate ids', () => {
    expect(new Set(ACTIONS.map((a) => a.id)).size).toBe(ACTIONS.length);
  });
  test('an unknown id resolves to nothing, never a neighbour', () => {
    expect(getAction('app.mut')).toBeUndefined();
    expect(getAction('app.mute ')).toBeUndefined();
    expect(defaultChord('app.mut', 'mac')).toBeNull();
    expect(defaultResolved('nope', 'win')).toBeNull();
  });
  test('restricted rows carry a guard list of valid chords; others carry none', () => {
    for (const row of ACTIONS) {
      if (row.rebind === 'restricted') {
        expect(row.guard?.length, row.id).toBeGreaterThan(0);
        for (const g of row.guard ?? []) expect(parseChord(g), g).not.toBeNull();
      } else expect(row.guard, row.id).toBeUndefined();
    }
  });
  test('quit, restart and settings stay fixed native-menu rows (D7)', () => {
    for (const id of ['app.quit', 'app.restart', 'app.settings']) {
      expect(getAction(id)).toMatchObject({ kind: 'native-menu', rebind: 'fixed' });
    }
  });
  test('global search defaults to Mod+K and panel search stays out of the shell terminal (D3, D5)', () => {
    expect(defaultChord('search.global', 'mac')).toBe('Mod+KeyK');
    expect(defaultChord('search.panel', 'win')).toBe('Mod+KeyF');
    expect(getAction('search.panel')?.scopes).not.toContain('terminal');
  });
  test('mute resolves Mod to Cmd on macOS and Ctrl elsewhere', () => {
    expect(defaultResolved('app.mute', 'mac')).toEqual({ ctrl: false, meta: true, alt: false, shift: true, code: 'KeyM' });
    expect(defaultResolved('app.mute', 'win')).toEqual({ ctrl: true, meta: false, alt: false, shift: true, code: 'KeyM' });
  });
  test('Settings lists the search rows now that they have handlers, and no other platform clipboard rows', () => {
    const ids = (p: 'mac' | 'win' | 'linux') => listedActions(p).map((a) => a.id);
    for (const p of PLATFORMS) {
      for (const id of ['search.global', 'search.panel', 'search.next', 'search.prev', 'search.close']) expect(ids(p)).toContain(id);
      expect(ids(p)).toContain('terminal.newline');
    }
    expect(ids('mac')).not.toContain('terminal.paste');
    expect(ids('win')).toContain('terminal.paste');
  });
  test('a row limited to some platforms has no default on the others', () => {
    for (const row of ACTIONS) {
      for (const p of PLATFORMS) {
        if (row.platforms && !row.platforms.includes(p)) expect(defaultChord(row.id, p), `${row.id}/${p}`).toBeNull();
      }
    }
  });
  test('clipboard keys are unbound on macOS', () => {
    expect(defaultChord('terminal.paste', 'mac')).toBeNull();
    expect(defaultChord('terminal.paste', 'linux')).toBe('Mod+KeyV');
  });
});

describe('chord', () => {
  test.each(['Mod+Shift+KeyM', 'Escape', 'Shift+Enter', 'Ctrl+Alt+Shift+Meta+F12', 'Mod+Comma', 'Alt+ArrowLeft'])(
    'round-trips %s', (text) => {
      const chord = parseChord(text);
      expect(chord).not.toBeNull();
      expect(formatChord(chord!)).toBe(text);
    });
  test('modifier order is canonicalised', () => {
    expect(normalizeChord('Shift+Mod+KeyM')).toBe('Mod+Shift+KeyM');
  });
  test.each([
    '', 'Mod+', '+KeyM', 'Mod', 'Shift', 'Hyper+KeyM', 'mod+KeyM', 'Mod+Mod+KeyM',
    'Mod+Ctrl+KeyM', 'Mod+Meta+KeyM', 'Mod+KeyMM', 'Mod+Key1', 'F25', 'Shift+Shift+Enter',
  ])('rejects malformed chord %j', (text) => {
    expect(parseChord(text)).toBeNull();
    expect(normalizeChord(text)).toBeNull();
  });
  test.each([undefined, null, 5, {}])('rejects non-string %j', (v) => expect(parseChord(v)).toBeNull());
  test('Mod resolves per platform', () => {
    const c = parseChord('Mod+KeyK')!;
    expect(resolveChord(c, 'mac')).toMatchObject({ meta: true, ctrl: false });
    expect(resolveChord(c, 'win')).toMatchObject({ meta: false, ctrl: true });
    expect(resolveChord(c, 'linux')).toMatchObject({ meta: false, ctrl: true });
  });
  test('an event folds back to the Mod form for its platform', () => {
    const ev = { ctrlKey: false, altKey: false, shiftKey: true, metaKey: true, code: 'KeyM' };
    expect(chordFromEvent(ev, 'mac')).toBe('Mod+Shift+KeyM');
    expect(chordFromEvent({ ...ev, ctrlKey: true, metaKey: false }, 'win')).toBe('Mod+Shift+KeyM');
    // Ctrl on a Mac is its own modifier, not Mod
    expect(chordFromEvent({ ...ev, ctrlKey: true, metaKey: false }, 'mac')).toBe('Ctrl+Shift+KeyM');
  });
  test('a bare modifier press is not a chord', () => {
    expect(chordFromEvent({ ctrlKey: true, altKey: false, shiftKey: false, metaKey: false, code: 'ControlLeft' }, 'win')).toBeNull();
  });
  test('display uses glyphs on macOS and words elsewhere; a layout map wins; garbage passes through', () => {
    expect(displayChord('Mod+Shift+KeyM', 'mac')).toBe('⇧⌘M');
    expect(displayChord('Mod+Shift+KeyM', 'win')).toBe('Ctrl+Shift+M');
    expect(displayChord('Mod+KeyQ', 'linux', { get: (c) => (c === 'KeyQ' ? 'a' : undefined) })).toBe('Ctrl+A');
    expect(displayChord('not a chord', 'mac')).toBe('not a chord');
  });
});
