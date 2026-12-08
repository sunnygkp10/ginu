/**
 * The one table of keyboard actions (keybindings design §2.3). A handler asks
 * for an action id, never a key. Ids are minted once and immutable; overrides
 * and bindings store the id, so an id that does not resolve is refused —
 * `getAction` returns `undefined`, never a neighbour (ADR 0035).
 *
 * Per-platform defaults live in `defaults.json` as data, so the Rust side can
 * read the same file later. Pure module: no DOM, no store.
 */
import defaultsJson from './defaults.json';
import { normalizeChord, parseChord, resolveChord, type Platform, type ResolvedChord } from './chord';

/**
 * `global` is OS-wide, `app` is the whole window, the rest are panels.
 * `finder` is a find bar while it is open — it stacks like an overlay, so its
 * Enter/Escape do not collide with the conversation's. `player` is a recorded
 * explainer's video player (pages/video) while focus is inside it.
 */
export type Scope = 'global' | 'app' | 'conversation' | 'feed' | 'terminal' | 'overlay' | 'finder' | 'player';
export type Kind = 'os-wide' | 'window' | 'native-menu' | 'terminal-translation';
/** `restricted` = rebindable only to a chord in the row's `guard` list. */
export type Rebind = 'free' | 'fixed' | 'restricted';

export interface ActionRow {
  id: string;
  label: string;
  /** Most rows have one scope; panel search is the same action in several panels. */
  scopes: Scope[];
  kind: Kind;
  rebind: Rebind;
  /** Only for `restricted`: the chords the row may be bound to. */
  guard?: string[];
  /** Fires while a text field has focus (find, send). Otherwise bare chords are ignored there. */
  inInput?: boolean;
  /** Terminal rows only: the key reaches the PTY when the action is unbound. */
  passthrough?: boolean;
  /** Only on these platforms; absent means all. Settings does not list the row elsewhere. */
  platforms?: Platform[];
  /**
   * Registered for a feature that has no handler yet. Reserved in the conflict
   * checks, but Settings does not list it: a row for a key that does nothing is
   * a lie. The lane that builds the feature removes this flag.
   */
  pending?: boolean;
  /**
   * The key works only in the VS Code extension's panel, never in the app's own
   * window. The row stays in the registry (the handler and conflict checks use
   * it), but Settings does not list it: a row for a key that does nothing here
   * is a lie.
   */
  vscodeOnly?: boolean;
}

export type DefaultChords = Record<Platform, string | null>;

const SEND_GUARD = ['Enter', 'Shift+Enter', 'Mod+Enter', 'Alt+Enter'];

const ROWS: ActionRow[] = [
  { id: 'app.mute', label: 'Mute / unmute microphone', scopes: ['global'], kind: 'os-wide', rebind: 'free' },
  { id: 'app.settings', label: 'Open Settings', scopes: ['app'], kind: 'native-menu', rebind: 'fixed' },
  { id: 'app.restart', label: 'Restart session', scopes: ['app'], kind: 'native-menu', rebind: 'fixed' },
  { id: 'app.quit', label: 'Quit Ginu', scopes: ['app'], kind: 'native-menu', rebind: 'fixed' },
  { id: 'ide.rename-tab', label: 'Rename tab', scopes: ['app'], kind: 'window', rebind: 'free', vscodeOnly: true },
  { id: 'overlay.close', label: 'Close the open panel', scopes: ['overlay'], kind: 'window', rebind: 'fixed', inInput: true },
  { id: 'conversation.send', label: 'Send message', scopes: ['conversation'], kind: 'window', rebind: 'restricted', guard: SEND_GUARD, inInput: true },
  { id: 'conversation.newline', label: 'New line in message', scopes: ['conversation'], kind: 'window', rebind: 'restricted', guard: SEND_GUARD, inInput: true },
  { id: 'conversation.clear', label: 'Dismiss a stuck transcript or command result', scopes: ['conversation'], kind: 'window', rebind: 'fixed', inInput: true },
  { id: 'terminal.newline', label: 'New line without submitting', scopes: ['terminal'], kind: 'terminal-translation', rebind: 'free', passthrough: true, inInput: true },
  { id: 'terminal.copy', label: 'Copy selection', scopes: ['terminal'], kind: 'terminal-translation', rebind: 'free', passthrough: true, inInput: true, platforms: ['win', 'linux'] },
  { id: 'terminal.copy-selection', label: 'Copy when text is selected, otherwise interrupt', scopes: ['terminal'], kind: 'terminal-translation', rebind: 'free', passthrough: true, inInput: true, platforms: ['win', 'linux'] },
  { id: 'terminal.paste', label: 'Paste', scopes: ['terminal'], kind: 'terminal-translation', rebind: 'free', passthrough: true, inInput: true, platforms: ['win', 'linux'] },
  { id: 'terminal.paste-shifted', label: 'Paste (alternate)', scopes: ['terminal'], kind: 'terminal-translation', rebind: 'free', passthrough: true, inInput: true, platforms: ['win', 'linux'] },
  { id: 'terminal.maximise', label: 'Full-screen the focused shell pane', scopes: ['terminal', 'app'], kind: 'window', rebind: 'free', inInput: true },
  { id: 'search.global', label: 'Search everything', scopes: ['app'], kind: 'window', rebind: 'free', inInput: true },
  // The shell terminal is not listed: Ctrl+F stays with the PTY (readline forward-char), decision D5.
  { id: 'search.panel', label: 'Find in this panel', scopes: ['conversation', 'feed'], kind: 'window', rebind: 'free', inInput: true },
  { id: 'search.next', label: 'Next match', scopes: ['finder'], kind: 'window', rebind: 'free', inInput: true },
  { id: 'search.prev', label: 'Previous match', scopes: ['finder'], kind: 'window', rebind: 'free', inInput: true },
  { id: 'search.close', label: 'Close find', scopes: ['finder'], kind: 'window', rebind: 'fixed', inInput: true },
  { id: 'player.play-pause', label: 'Play or pause', scopes: ['player'], kind: 'window', rebind: 'free' },
  { id: 'player.previous-chapter', label: 'Previous chapter', scopes: ['player'], kind: 'window', rebind: 'free' },
  { id: 'player.next-chapter', label: 'Next chapter', scopes: ['player'], kind: 'window', rebind: 'free' },
  { id: 'player.fullscreen', label: 'Full screen on or off', scopes: ['player'], kind: 'window', rebind: 'free' },
  { id: 'player.captions', label: 'Captions on or off', scopes: ['player'], kind: 'window', rebind: 'free' },
];

/** Build the lookup. A duplicate id is a programming error and throws at module load. */
export function defineRegistry(rows: ActionRow[]): ReadonlyMap<string, ActionRow> {
  const map = new Map<string, ActionRow>();
  for (const row of rows) {
    if (map.has(row.id)) throw new Error(`duplicate action id: ${row.id}`);
    map.set(row.id, row);
  }
  return map;
}

const REGISTRY = defineRegistry(ROWS);
const DEFAULTS = defaultsJson as Record<string, DefaultChords>;

export const ACTIONS: readonly ActionRow[] = ROWS;

/** The row for `id`, or `undefined` — never a near match. */
export function getAction(id: string): ActionRow | undefined {
  return REGISTRY.get(id);
}

/** Canonical default chord for this platform; `null` = deliberately unbound or unknown id. */
export function defaultChord(id: string, platform: Platform): string | null {
  if (!REGISTRY.has(id)) return null;
  const raw = DEFAULTS[id]?.[platform];
  return raw == null ? null : normalizeChord(raw);
}

export function defaultResolved(id: string, platform: Platform): ResolvedChord | null {
  const text = defaultChord(id, platform);
  const chord = text ? parseChord(text) : null;
  return chord ? resolveChord(chord, platform) : null;
}

/** Ids carried by `defaults.json`; the tests hold it to exactly the registry. */
export const DEFAULT_IDS: readonly string[] = Object.keys(DEFAULTS);

/** The rows Settings lists on this platform: not another platform's, and none without a handler yet, none that work only in the VS Code panel. */
export function listedActions(platform: Platform): ActionRow[] {
  return ACTIONS.filter((a) => !a.pending && !a.vscodeOnly && (!a.platforms || a.platforms.includes(platform)));
}
