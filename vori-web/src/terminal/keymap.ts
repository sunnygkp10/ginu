/**
 * The shell terminal's key translations, as registry actions (keybindings
 * design §2.4). xterm.js asks `shimKeyEvent` about every keydown; the answer
 * comes from the one dispatcher with the `terminal` scope, so these keys are
 * listed in Settings, rebindable, and refused where they would shadow a
 * protected shell key. A key bound to no terminal action goes on to the PTY.
 *
 *  - `terminal.newline` — xterm.js's legacy encoding sends plain CR for both
 *    Enter and Shift+Enter, so Claude Code's "newline, don't submit" can never
 *    arrive through it. `\x1b\r` (ESC CR) is the exact sequence Claude Code's
 *    own `/terminal-setup` writes into VS Code's and Zed's keybindings for
 *    this key; VS Code's terminal is xterm.js too. The dispatcher's
 *    preventDefault matters: without it the textarea inserts a real newline
 *    behind the bytes and that trailing CR submits the line.
 *  - Windows and Linux copy and paste (shell-redesign design §4). macOS has no
 *    default for these rows — Cmd+C/V never reach the terminal as control
 *    bytes and Ctrl+C there is always SIGINT.
 *      `terminal.copy-selection`  Ctrl+C copies when there is a selection and
 *                                 otherwise falls through: ^C must never be swallowed.
 *      `terminal.copy`            Ctrl+Shift+C always copies, never sends ^C.
 *      `terminal.paste` / `-shifted`  leave the paste to the browser: the
 *                                 textarea's native paste event reaches xterm.js,
 *                                 which wraps it in bracketed-paste if asked.
 */
import { dispatcher } from '../keys/dispatch';

/** ESC CR. */
export const NEWLINE_BYTES = new Uint8Array([0x1b, 0x0d]);

export interface TerminalKeyContext {
  /** The element xterm is mounted in; only keys pressed inside it are ours. */
  host: () => Element | null;
  send: (bytes: Uint8Array) => void;
  getSelection: () => string;
  copy: (text: string) => void;
}

type Dispatcher = Pick<typeof dispatcher, 'subscribe' | 'handle'>;

/** Subscribe the terminal's actions for one terminal. Returns the unsubscribe. */
export function bindTerminalKeys(ctx: TerminalKeyContext, d: Dispatcher = dispatcher): () => void {
  const within = ctx.host;
  const copySelection = () => {
    const sel = ctx.getSelection();
    if (sel) ctx.copy(sel);
  };
  const off = [
    d.subscribe('terminal.newline', () => { ctx.send(NEWLINE_BYTES); }, { within }),
    // with no selection this is not ours: xterm sends ^C
    d.subscribe('terminal.copy-selection', () => {
      if (!ctx.getSelection()) return false;
      copySelection();
    }, { within }),
    d.subscribe('terminal.copy', () => { copySelection(); }, { within }),
    d.subscribe('terminal.paste', () => 'native', { within }),
    d.subscribe('terminal.paste-shifted', () => 'native', { within }),
  ];
  return () => off.forEach((f) => f());
}

/**
 * Wired through xterm.js's `attachCustomKeyEventHandler`: true means xterm.js
 * should process the key as usual, false means a terminal action took it (and
 * xterm.js must not ALSO send its own encoding).
 */
export function shimKeyEvent(e: KeyboardEvent, d: Dispatcher = dispatcher): boolean {
  if (e.type !== 'keydown') return true;
  return !d.handle(e, { scopes: ['terminal'] });
}
