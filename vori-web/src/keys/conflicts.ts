/**
 * Conflict and reservation checks (keybindings design §2.5). Pure functions
 * of (registry, overrides, platform): no UI, no store, no DOM.
 *
 * A chord is refused, in this order of reasoning:
 *   invalid → unknown action → fixed/guarded row → reserved by the OS →
 *   bare key where it would fire while typing → shadows a protected terminal
 *   key → collides with another vori binding.
 * Warnings (Linux Super chords, browser-reserved chords on a web build) do
 * not refuse. A global hotkey another app already owns is only discoverable
 * by really registering it (Rust, later); that is not decided here.
 *
 * Overrides name action ids. An id that no longer resolves is dropped and
 * reported by `effectiveBindings`, never applied to something else (ADR 0035).
 */
import { normalizeChord, parseChord, resolveChord, type Platform, type ResolvedChord } from './chord';
import { ACTIONS, defaultChord, getAction, type ActionRow, type Scope } from './registry';

export type Overrides = Record<string, Partial<Record<Platform, string | null>>>;
/** id → canonical chord for one platform; `null` = unbound. */
export type Bindings = Record<string, string | null>;

export type Refusal =
  | { kind: 'invalid' }
  | { kind: 'unknown-action' }
  | { kind: 'fixed' }
  | { kind: 'guard'; allowed: string[] }
  | { kind: 'reserved'; why: string }
  | { kind: 'bare-key' }
  | { kind: 'protected-terminal'; why: string }
  | { kind: 'conflict'; withId: string; withLabel: string; withScope: Scope; swappable: boolean };

export interface Warning { kind: 'super-key' | 'browser-reserved'; why: string }

export type Verdict =
  | { ok: true; warnings: Warning[] }
  | { ok: false; refusal: Refusal };

/** global ⊃ app ⊃ each panel scope. Panel scopes are siblings of one another. */
const PARENT: Record<Scope, Scope | null> = {
  global: null, app: 'global', conversation: 'app', feed: 'app', terminal: 'app', overlay: 'app', finder: 'app',
  player: 'app',
};

function ancestors(scope: Scope): Scope[] {
  const out: Scope[] = [];
  for (let s: Scope | null = scope; s; s = PARENT[s]) out.push(s);
  return out;
}

/** Same scope, or one is an ancestor of the other. Siblings are unrelated. */
export function scopesRelated(a: Scope, b: Scope): boolean {
  return ancestors(a).includes(b) || ancestors(b).includes(a);
}

// ---- OS reservation -------------------------------------------------------

interface Reserved { chord: string; why: string; warn?: boolean }

// Written in resolved terms (Meta = Cmd on a Mac). Media keys on the macOS Fn
// row are not distinguishable by `KeyboardEvent.code`, so they are not here.
const MAC_RESERVED: Reserved[] = [
  { chord: 'Meta+Space', why: 'Spotlight' },
  { chord: 'Meta+Tab', why: 'the app switcher' },
  { chord: 'Meta+Shift+Digit3', why: 'screenshot' },
  { chord: 'Meta+Shift+Digit4', why: 'screenshot' },
  { chord: 'Meta+Shift+Digit5', why: 'screenshot' },
  { chord: 'Meta+Alt+Escape', why: 'Force Quit' },
  { chord: 'Ctrl+Meta+KeyQ', why: 'Lock Screen' },
  { chord: 'Meta+KeyH', why: 'Hide' },
  { chord: 'Meta+KeyM', why: 'Minimise' },
  { chord: 'Ctrl+Space', why: 'input source switching' },
];
const WIN_RESERVED: Reserved[] = [
  { chord: 'Alt+Tab', why: 'the window switcher' },
  { chord: 'Alt+F4', why: 'closing a window' },
  { chord: 'Ctrl+Alt+Delete', why: 'the security screen' },
  { chord: 'Ctrl+Shift+Escape', why: 'Task Manager' },
  { chord: 'Ctrl+Escape', why: 'the Start menu' },
];
const LINUX_RESERVED: Reserved[] = [
  { chord: 'Alt+Tab', why: 'the window switcher' },
  { chord: 'Alt+F2', why: 'the run dialog' },
  ...Array.from({ length: 12 }, (_, i) => ({ chord: `Ctrl+Alt+F${i + 1}`, why: 'switching virtual console' })),
];
/** Browser chords: only a problem on a web build, where the page does not own them. */
const BROWSER_RESERVED = ['KeyT', 'KeyW', 'KeyN', 'KeyL', 'KeyR'];

function key(r: ResolvedChord): string {
  return [r.ctrl && 'Ctrl', r.alt && 'Alt', r.shift && 'Shift', r.meta && 'Meta', r.code].filter(Boolean).join('+');
}
function resolvedKey(text: string, platform: Platform): string | null {
  const c = parseChord(text);
  return c ? key(resolveChord(c, platform)) : null;
}

// Tables are written in a readable modifier order; compare in the one order `key` emits.
const canon = (list: Reserved[]): Reserved[] => list.map((r) => ({ ...r, chord: resolvedKey(r.chord, 'win') ?? r.chord }));
const RESERVED: Record<Platform, Reserved[]> = { mac: canon(MAC_RESERVED), win: canon(WIN_RESERVED), linux: canon(LINUX_RESERVED) };

export function reservedBy(chord: ResolvedChord, platform: Platform): Reserved | null {
  const k = key(chord);
  const hit = RESERVED[platform].find((r) => r.chord === k);
  if (hit) return hit;
  // Windows owns every Win-key chord.
  if (platform === 'win' && chord.meta) return { chord: k, why: 'Windows (every Win-key shortcut belongs to the system)' };
  // On Linux the Super key belongs to the desktop environment, which varies: warn, don't refuse.
  if (platform === 'linux' && chord.meta) return { chord: k, why: 'your desktop environment, which often uses Super', warn: true };
  return null;
}

// ---- rules -----------------------------------------------------------------

const FUNCTION_KEY = /^F([1-9]|1[0-9]|2[0-4])$/;
const PROTECTED_TERMINAL = ['Ctrl+KeyC', 'Ctrl+KeyD', 'Ctrl+KeyZ', 'Ctrl+KeyL', 'Escape', 'Tab', 'Enter',
  'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'];

/** Bare keys and Shift-only chords would fire while the person types. */
export function isBare(r: ResolvedChord, platform: Platform): boolean {
  if (FUNCTION_KEY.test(r.code)) return false;
  if (r.ctrl || r.meta) return false;
  return !(r.alt && platform !== 'mac'); // Option+letter types a character on a Mac
}

/** The part of `checkBinding` that applies to defaults too: no fixed/guard rule. */
export function checkChord(
  id: string, chordText: string, platform: Platform, bindings: Bindings, opts: { web?: boolean } = {},
): Verdict {
  const row = getAction(id);
  if (!row) return { ok: false, refusal: { kind: 'unknown-action' } };
  const chord = parseChord(chordText);
  if (!chord) return { ok: false, refusal: { kind: 'invalid' } };
  const r = resolveChord(chord, platform);
  const warnings: Warning[] = [];

  const reserved = reservedBy(r, platform);
  if (reserved?.warn) warnings.push({ kind: 'super-key', why: reserved.why });
  else if (reserved) return { ok: false, refusal: { kind: 'reserved', why: reserved.why } };

  if (row.scopes.some((s) => s === 'global' || s === 'app') && isBare(r, platform)) {
    return { ok: false, refusal: { kind: 'bare-key' } };
  }

  // Selection-gated copy is the one action allowed on Ctrl+C: it falls through to ^C with no selection.
  if (row.scopes.includes('terminal') && id !== 'terminal.copy-selection') {
    const hit = PROTECTED_TERMINAL.find((p) => p === key(r));
    if (hit) return { ok: false, refusal: { kind: 'protected-terminal', why: hit } };
  }

  for (const other of ACTIONS) {
    if (other.id === id) continue;
    const bound = bindings[other.id];
    if (!bound || resolvedKey(bound, platform) !== key(r)) continue;
    const clash = row.scopes.flatMap((a) => other.scopes.filter((b) => scopesRelated(a, b)));
    if (clash.length) {
      return { ok: false, refusal: { kind: 'conflict', withId: other.id, withLabel: other.label, withScope: clash[0], swappable: other.rebind !== 'fixed' } };
    }
  }

  if (opts.web && r.code && BROWSER_RESERVED.includes(r.code) && (r.ctrl || r.meta)) {
    warnings.push({ kind: 'browser-reserved', why: 'the browser may take this key before the page sees it' });
  }
  return { ok: true, warnings };
}

/** Whether `row` may be rebound to `chordText` at all (fixed rows never; restricted rows only inside their guard). */
export function checkRebindable(row: ActionRow, chordText: string): Refusal | null {
  if (row.rebind === 'fixed') return { kind: 'fixed' };
  if (row.rebind === 'restricted') {
    const allowed = row.guard ?? [];
    const norm = normalizeChord(chordText);
    if (!norm || !allowed.map(normalizeChord).includes(norm)) return { kind: 'guard', allowed };
  }
  return null;
}

/** Full check for a user rebind of `id` to `chordText`. */
export function checkBinding(
  id: string, chordText: string, platform: Platform, bindings: Bindings, opts: { web?: boolean } = {},
): Verdict {
  const row = getAction(id);
  if (!row) return { ok: false, refusal: { kind: 'unknown-action' } };
  if (!parseChord(chordText)) return { ok: false, refusal: { kind: 'invalid' } };
  const refusal = checkRebindable(row, chordText);
  if (refusal) return { ok: false, refusal };
  return checkChord(id, chordText, platform, bindings, opts);
}

/**
 * Defaults plus overrides for one platform. An override for an id the registry
 * does not know is dropped and listed in `dropped`; a malformed chord, or a
 * fixed row's override, likewise — the default stands.
 */
export function effectiveBindings(platform: Platform, overrides: Overrides | undefined): { bindings: Bindings; dropped: string[] } {
  const bindings: Bindings = {};
  for (const row of ACTIONS) bindings[row.id] = defaultChord(row.id, platform);
  const dropped: string[] = [];
  for (const [id, byPlatform] of Object.entries(overrides ?? {})) {
    const row = getAction(id);
    const has = byPlatform && Object.prototype.hasOwnProperty.call(byPlatform, platform);
    if (!row) { dropped.push(id); continue; }
    if (!has) continue;
    const value = byPlatform[platform];
    if (value === null) {
      if (row.rebind === 'fixed') dropped.push(id); else bindings[id] = null;
      continue;
    }
    const norm = normalizeChord(value);
    if (!norm || checkRebindable(row, norm)) { dropped.push(id); continue; }
    bindings[id] = norm;
  }
  return { bindings, dropped };
}
