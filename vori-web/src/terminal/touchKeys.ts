/**
 * The phone's terminal key strip, as pure logic: which bytes each strip key
 * sends, the sticky Ctrl latch, and when the strip shows. No DOM here, so the
 * byte table and the visibility rule are testable on their own; the component
 * (`KeyStrip.tsx`) and the gesture wiring (`useTerminalTouch.ts`) only call it.
 *
 * A phone keyboard has no Esc, Tab, Ctrl or arrows, and a TUI's "trust this
 * workspace" prompt needs them. Each key sends exactly what the real key sends
 * a terminal — xterm.js's own encoding, so a program cannot tell the strip
 * from a physical keyboard.
 */

export type StripKey = 'esc' | 'tab' | 'ctrl' | 'up' | 'down' | 'left' | 'right';

/** The strip's keys, left to right. */
export const STRIP_KEYS: readonly { key: StripKey; label: string; aria: string }[] = [
  { key: 'esc', label: 'Esc', aria: 'Escape' },
  { key: 'tab', label: 'Tab', aria: 'Tab' },
  { key: 'ctrl', label: 'Ctrl', aria: 'Control' },
  { key: 'up', label: '↑', aria: 'Up arrow' },
  { key: 'down', label: '↓', aria: 'Down arrow' },
  { key: 'left', label: '←', aria: 'Left arrow' },
  { key: 'right', label: '→', aria: 'Right arrow' },
];

const ARROW_FINAL = { up: 'A', down: 'B', right: 'C', left: 'D' } as const;

/**
 * The bytes for one strip key (never `ctrl` itself — that one only latches).
 * `appCursor` is the terminal's application-cursor-keys mode (DECCKM): a
 * program that set it expects `ESC O A`, otherwise `ESC [ A`. With Ctrl
 * latched an arrow is the modified form `ESC [ 1 ; 5 A` (xterm's, and what a
 * real Ctrl+Up sends in either mode); Esc and Tab have no control variant.
 */
export function stripKeyBytes(key: Exclude<StripKey, 'ctrl'>, opts: { appCursor: boolean; ctrl?: boolean }): string {
  if (key === 'esc') return '\x1b';
  if (key === 'tab') return '\t';
  const final = ARROW_FINAL[key];
  if (opts.ctrl) return `\x1b[1;5${final}`;
  return opts.appCursor ? `\x1bO${final}` : `\x1b[${final}`;
}

/**
 * Ctrl + a typed character, as the terminal would send it: the character
 * masked to its low five bits (`c` → 0x03, `[` → 0x1b, `?` → 0x7f). A
 * character with no control form (digits, most punctuation, anything
 * non-ASCII) comes back unchanged — the latch still spends itself on it.
 */
export function applyCtrl(ch: string): string {
  if (ch.length !== 1) return ch;
  const c = ch.charCodeAt(0);
  if (c >= 0x61 && c <= 0x7a) return String.fromCharCode(c - 0x60);   // a–z
  if (c >= 0x40 && c <= 0x5f) return String.fromCharCode(c - 0x40);   // @ A–Z [ \ ] ^ _
  if (c === 0x3f) return '\x7f';                                      // ?
  if (c === 0x20) return '\x00';                                      // space
  return ch;
}

/**
 * The sticky, one-shot Ctrl latch. Tap Ctrl: latched. The next key — a strip
 * key or a character from the phone keyboard — spends it. Tapping Ctrl again
 * before that un-latches it.
 */
export interface CtrlLatch {
  readonly active: boolean;
  toggle(): void;
  /** Spend the latch on the next typed data: returns what to send. */
  filter(data: string): string;
  /** Spend the latch (a strip key used it) and report whether it was set. */
  consume(): boolean;
  clear(): void;
  subscribe(fn: () => void): () => void;
}

export function createCtrlLatch(): CtrlLatch {
  let active = false;
  const subs = new Set<() => void>();
  const set = (v: boolean) => { if (active !== v) { active = v; subs.forEach((f) => f()); } };
  return {
    get active() { return active; },
    toggle() { set(!active); },
    consume() { const was = active; set(false); return was; },
    clear() { set(false); },
    filter(data) {
      if (!active) return data;
      set(false);
      // only a single typed character is a Ctrl chord; a paste or a
      // composed run goes through untouched
      return applyCtrl(data);
    },
    subscribe(fn) { subs.add(fn); return () => { subs.delete(fn); }; },
  };
}

/** What a tap on a strip key sends — `null` for Ctrl, which only toggles. */
export function pressStripKey(key: StripKey, latch: CtrlLatch, appCursor: boolean): string | null {
  if (key === 'ctrl') { latch.toggle(); return null; }
  const ctrl = latch.consume();
  return stripKeyBytes(key, { appCursor, ctrl });
}

// ── visibility ─────────────────────────────────────────────────────────────

/** A shrink of the visual viewport this big is the on-screen keyboard (the
 *  prediction bar alone is ~40px and must not count). */
export const KEYBOARD_MIN_PX = 120;

/**
 * Whether the soft keyboard is open: the visual viewport has shrunk well
 * below the tallest it has been. `baseline` is the largest viewport height
 * seen (the layout viewport on iOS, which does not shrink; the pre-keyboard
 * height where the WebView resizes both).
 */
export function keyboardOpen(baseline: number, viewportHeight: number): boolean {
  return baseline - viewportHeight >= KEYBOARD_MIN_PX;
}

/** The strip shows only on a touch device, with the terminal focused and the
 *  keyboard up — and never over a stopped, read-only shell. */
export function stripVisible(s: { touch: boolean; focused: boolean; keyboardOpen: boolean; readOnly?: boolean }): boolean {
  return s.touch && s.focused && s.keyboardOpen && !s.readOnly;
}

/** Where the strip sits, in fixed-position (layout viewport) coordinates:
 *  directly above the keyboard, i.e. pinned to the visual viewport's bottom. */
export function stripPlacement(vv: { offsetTop: number; offsetLeft: number; height: number; width: number }, stripHeight: number):
  { top: number; left: number; width: number } {
  return { top: vv.offsetTop + vv.height - stripHeight, left: vv.offsetLeft, width: vv.width };
}
