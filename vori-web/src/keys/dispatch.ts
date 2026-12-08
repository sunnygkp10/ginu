/**
 * The one keydown dispatcher (keybindings design §2.4). Handlers subscribe to
 * an action id; this module finds the chord, decides which scope the key was
 * pressed in, and calls the right subscriber. A handler never names a key.
 *
 * Scope resolution
 *  - DOM scopes come from the nearest `data-key-scope` ancestors of the event
 *    target, nearest first, then `app`, then `global`.
 *  - `overlay` and `finder` are STACKED scopes: they apply wherever focus is,
 *    outrank the DOM scopes, and `finder` outranks `overlay`. Within one
 *    action the most recent subscriber is the topmost, and only it fires — so
 *    Escape closes the topmost overlay, not all of them.
 *  - A bare key or Shift-only chord is ignored while a text field has focus,
 *    unless the action is declared `inInput`.
 *  - An unbound chord returns "not handled" and is never `preventDefault`ed.
 *  - Events inside a `terminal` scope belong to the xterm hook, which calls
 *    `handle` itself with the explicit scope; the window listener skips them.
 */
import { chordFromEvent, detectPlatform, parseChord, resolveChord, type Platform } from './chord';
import { effectiveBindings, isBare, type Bindings, type Overrides } from './conflicts';
import { getAction, type Scope } from './registry';

/**
 * Return `false` to decline: the next candidate gets the key. Return `'native'`
 * to take the key without cancelling it — the browser's own default (a paste
 * event) still has to happen.
 */
export type ActionHandler = (e: KeyboardEvent) => void | boolean | 'native';
export interface SubscribeOptions {
  /** Checked at dispatch; a subscriber whose `when` is false is skipped. */
  when?: () => boolean;
  /**
   * Only keys pressed inside this element reach the handler. For a handler that
   * belongs to one widget when several are mounted (two message boxes), so the
   * Enter in one never sends the other's text.
   */
  within?: () => Element | null;
}
interface Entry { fn: ActionHandler; when?: () => boolean; within?: () => Element | null }

const STACKED: Scope[] = ['finder', 'overlay']; // highest priority first
type KeyEventLike = Pick<KeyboardEvent, 'ctrlKey' | 'altKey' | 'shiftKey' | 'metaKey' | 'code' | 'isComposing' | 'target' | 'preventDefault'>;

export interface HandleOptions {
  /** Explicit scope chain, nearest first, instead of reading the DOM (the xterm hook). */
  scopes?: Scope[];
}

function isTextField(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  if (!el || typeof el.tagName !== 'string') return false;
  return el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.isContentEditable === true;
}

export function domScopes(target: EventTarget | null): Scope[] {
  const out: Scope[] = [];
  for (let el = target as Element | null; el && typeof el.getAttribute === 'function'; el = el.parentElement) {
    const scope = el.getAttribute('data-key-scope') as Scope | null;
    if (scope && !out.includes(scope)) out.push(scope);
  }
  for (const s of ['app', 'global'] as const) if (!out.includes(s)) out.push(s);
  return out;
}

export function createDispatcher(platform: Platform, initial?: Bindings) {
  let bindings: Bindings = initial ?? effectiveBindings(platform, undefined).bindings;
  const subscribers = new Map<string, Entry[]>();
  let paused = 0;

  /** The topmost subscriber for `id` that is currently willing and applies to where the key was pressed. */
  function live(id: string, target: EventTarget | null): Entry | undefined {
    const list = subscribers.get(id);
    if (!list) return undefined;
    for (let i = list.length - 1; i >= 0; i--) {
      const entry = list[i];
      if (entry.when && !entry.when()) continue;
      if (entry.within) {
        const box = entry.within();
        if (!box || !target || !box.contains(target as Node)) continue;
      }
      return entry;
    }
    return undefined;
  }

  /** Lower is higher priority; `null` = this action does not apply to the key's scope chain. */
  function rank(scopes: readonly Scope[], chain: Scope[]): number | null {
    let best: number | null = null;
    for (const s of scopes) {
      const stacked = STACKED.indexOf(s);
      let r: number;
      if (stacked >= 0) r = stacked - STACKED.length; // below zero: outranks every DOM scope
      else {
        r = chain.indexOf(s);
        if (r < 0) continue;
      }
      if (best === null || r < best) best = r;
    }
    return best;
  }

  function handle(e: KeyEventLike, opts: HandleOptions = {}): boolean {
    if (paused || e.isComposing) return false;
    const chord = chordFromEvent(e, platform);
    if (!chord) return false;
    const parsed = parseChord(chord);
    if (!parsed) return false;
    const resolved = resolveChord(parsed, platform);
    const chain = opts.scopes ?? domScopes(e.target);
    const typing = isTextField(e.target);

    const candidates: { id: string; rank: number }[] = [];
    for (const [id, bound] of Object.entries(bindings)) {
      if (bound !== chord) continue;
      const row = getAction(id);
      if (!row || !live(id, e.target)) continue;
      if (typing && !row.inInput && isBare(resolved, platform)) continue;
      const r = rank(row.scopes, chain);
      if (r !== null) candidates.push({ id, rank: r });
    }
    candidates.sort((a, b) => a.rank - b.rank);
    for (const { id } of candidates) {
      const entry = live(id, e.target);
      if (!entry) continue;
      const result = entry.fn(e as KeyboardEvent);
      if (result === false) continue;
      if (result !== 'native') e.preventDefault();
      return true;
    }
    return false;
  }

  return {
    handle,
    /** Register a handler for an action. An unknown id is refused: nothing is registered. */
    subscribe(id: string, fn: ActionHandler, opts: SubscribeOptions = {}): () => void {
      if (!getAction(id)) {
        console.warn(`keys: refusing to subscribe to unknown action "${id}"`);
        return () => {};
      }
      const entry: Entry = { fn, when: opts.when, within: opts.within };
      subscribers.set(id, [...(subscribers.get(id) ?? []), entry]);
      return () => {
        const rest = (subscribers.get(id) ?? []).filter((x) => x !== entry);
        if (rest.length) subscribers.set(id, rest); else subscribers.delete(id);
      };
    },
    /** Replace the live table in place; takes effect on the next key, no remount. */
    setBindings(next: Bindings) { bindings = next; },
    /** Defaults plus overrides for this platform. Returns the ids dropped as unresolvable. */
    applyOverrides(overrides: Overrides | undefined): string[] {
      const eff = effectiveBindings(platform, overrides);
      bindings = eff.bindings;
      return eff.dropped;
    },
    getBindings: (): Bindings => bindings,
    /** Suspend dispatch (the shortcut editor's capture mode). Returns the resume function. */
    pause(): () => void {
      paused++;
      let done = false;
      return () => { if (!done) { done = true; paused--; } };
    },
    platform,
  };
}

export const dispatcher = createDispatcher(detectPlatform());

/**
 * Install the single window listener. Safe to call twice; returns the uninstall.
 * It listens in the BUBBLE phase on purpose: an inline editor that handles its
 * own Escape and stops propagation (a rename box inside an open menu) keeps
 * that behaviour, as it had when each overlay had its own window listener.
 */
let installed: (() => void) | null = null;
export function installDispatcher(target: Pick<Window, 'addEventListener' | 'removeEventListener'> = window): () => void {
  if (installed) return installed;
  const listener = (e: Event) => {
    const ev = e as KeyboardEvent;
    if (ev.defaultPrevented) return; // a local handler (an inline editor's Escape) already took it
    const el = ev.target as Element | null;
    if (el && typeof el.closest === 'function' && el.closest('[data-key-scope="terminal"]')) return;
    dispatcher.handle(ev);
  };
  target.addEventListener('keydown', listener);
  installed = () => { target.removeEventListener('keydown', listener); installed = null; };
  return installed;
}
