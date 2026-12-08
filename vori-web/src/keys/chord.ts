/**
 * Chord encoding (keybindings design §2.3, decision D8): modifiers plus the
 * PHYSICAL `KeyboardEvent.code`, as one canonical string — `Mod+Shift+KeyM`.
 * One encoding serves the page matcher and, later, Rust's `Code::KeyM`.
 *
 * `Mod` is written once and resolved per platform: Cmd on macOS, Ctrl
 * elsewhere. `Mod` cannot be combined with `Ctrl` or `Meta` — which key it
 * would mean is ambiguous, so the string is rejected rather than guessed at.
 *
 * Everything here is pure: no DOM, no store.
 */

export type Platform = 'mac' | 'win' | 'linux';

export interface Chord {
  mod: boolean;
  ctrl: boolean;
  alt: boolean;
  shift: boolean;
  meta: boolean;
  code: string;
}

/** A chord with `Mod` resolved: exactly the modifiers the keyboard really holds. */
export interface ResolvedChord {
  ctrl: boolean;
  alt: boolean;
  shift: boolean;
  meta: boolean;
  code: string;
}

/** Canonical modifier order. `formatChord` always emits in this order. */
const MODIFIER_ORDER = ['Mod', 'Ctrl', 'Alt', 'Shift', 'Meta'] as const;

const NAMED_CODES = new Set([
  'Escape', 'Enter', 'Space', 'Tab', 'Backspace', 'Delete', 'Insert',
  'Home', 'End', 'PageUp', 'PageDown',
  'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight',
  'Comma', 'Period', 'Slash', 'Backslash', 'Semicolon', 'Quote',
  'BracketLeft', 'BracketRight', 'Minus', 'Equal', 'Backquote',
]);
const CODE_PATTERN = /^(Key[A-Z]|Digit[0-9]|F([1-9]|1[0-9]|2[0-4]))$/;

export function isKnownCode(code: string): boolean {
  return NAMED_CODES.has(code) || CODE_PATTERN.test(code);
}

/** Parse a canonical or hand-written chord string; `null` when malformed. */
export function parseChord(text: unknown): Chord | null {
  if (typeof text !== 'string' || !text) return null;
  const parts = text.split('+');
  const code = parts.pop() as string;
  if (!isKnownCode(code)) return null;
  const seen = new Set<string>();
  for (const part of parts) {
    if (!(MODIFIER_ORDER as readonly string[]).includes(part) || seen.has(part)) return null;
    seen.add(part);
  }
  if (seen.has('Mod') && (seen.has('Ctrl') || seen.has('Meta'))) return null;
  return {
    mod: seen.has('Mod'), ctrl: seen.has('Ctrl'), alt: seen.has('Alt'),
    shift: seen.has('Shift'), meta: seen.has('Meta'), code,
  };
}

export function formatChord(chord: Chord): string {
  const held: Record<(typeof MODIFIER_ORDER)[number], boolean> = {
    Mod: chord.mod, Ctrl: chord.ctrl, Alt: chord.alt, Shift: chord.shift, Meta: chord.meta,
  };
  return [...MODIFIER_ORDER.filter((m) => held[m]), chord.code].join('+');
}

/** Parse then re-emit, so equal chords compare equal as strings; `null` when malformed. */
export function normalizeChord(text: unknown): string | null {
  const chord = parseChord(text);
  return chord ? formatChord(chord) : null;
}

export function resolveChord(chord: Chord, platform: Platform): ResolvedChord {
  const mac = platform === 'mac';
  return {
    ctrl: chord.ctrl || (chord.mod && !mac),
    meta: chord.meta || (chord.mod && mac),
    alt: chord.alt, shift: chord.shift, code: chord.code,
  };
}

/** Fold a resolved chord back to the canonical `Mod` form for `platform`. */
export function unresolveChord(r: ResolvedChord, platform: Platform): Chord {
  const mac = platform === 'mac';
  const mod = mac ? r.meta : r.ctrl;
  return { mod, ctrl: mac ? r.ctrl : false, alt: r.alt, shift: r.shift, meta: mac ? false : r.meta, code: r.code };
}

type EventLike = Pick<KeyboardEvent, 'ctrlKey' | 'altKey' | 'shiftKey' | 'metaKey' | 'code'>;

/** The canonical chord string for a keydown, or `null` for a bare modifier press. */
export function chordFromEvent(e: EventLike, platform: Platform): string | null {
  if (!isKnownCode(e.code)) return null;
  return formatChord(unresolveChord(
    { ctrl: e.ctrlKey, alt: e.altKey, shift: e.shiftKey, meta: e.metaKey, code: e.code }, platform));
}

export function detectPlatform(nav: { platform?: string; userAgent?: string } = typeof navigator === 'undefined' ? {} : navigator): Platform {
  const text = `${nav.platform ?? ''} ${nav.userAgent ?? ''}`;
  if (/mac|iphone|ipad/i.test(text)) return 'mac';
  if (/win/i.test(text)) return 'win';
  return 'linux';
}

const GLYPHS: Record<Platform, Record<string, string>> = {
  mac: { Ctrl: '⌃', Alt: '⌥', Shift: '⇧', Meta: '⌘' },
  win: { Ctrl: 'Ctrl', Alt: 'Alt', Shift: 'Shift', Meta: 'Win' },
  linux: { Ctrl: 'Ctrl', Alt: 'Alt', Shift: 'Shift', Meta: 'Super' },
};
const CODE_LABELS: Record<string, string> = {
  Escape: 'Esc', Space: 'Space', ArrowUp: '↑', ArrowDown: '↓', ArrowLeft: '←', ArrowRight: '→',
  Comma: ',', Period: '.', Slash: '/', Backslash: '\\', Semicolon: ';', Quote: "'",
  BracketLeft: '[', BracketRight: ']', Minus: '-', Equal: '=', Backquote: '`',
};

/** Static key label; `layout` (from `navigator.keyboard.getLayoutMap()`) wins when it has the code. */
export function displayCode(code: string, layout?: { get(code: string): string | undefined }): string {
  const fromLayout = layout?.get(code);
  if (fromLayout) return fromLayout.length === 1 ? fromLayout.toUpperCase() : fromLayout;
  if (CODE_LABELS[code]) return CODE_LABELS[code];
  if (code.startsWith('Key')) return code.slice(3);
  if (code.startsWith('Digit')) return code.slice(5);
  return code;
}

/** Human text for a chord on `platform`. Malformed input is returned unchanged, never thrown on. */
export function displayChord(text: string, platform: Platform, layout?: { get(code: string): string | undefined }): string {
  const chord = parseChord(text);
  if (!chord) return text;
  const r = resolveChord(chord, platform);
  const glyph = GLYPHS[platform];
  const mods = (['ctrl', 'alt', 'shift', 'meta'] as const)
    .filter((m) => r[m]).map((m) => glyph[{ ctrl: 'Ctrl', alt: 'Alt', shift: 'Shift', meta: 'Meta' }[m]]);
  const key = displayCode(chord.code, layout);
  return platform === 'mac' ? [...mods, key].join('') : [...mods, key].join('+');
}
