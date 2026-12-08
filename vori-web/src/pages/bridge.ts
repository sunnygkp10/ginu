/**
 * The host's side of the page bridge (htmlpad design §5.4).
 *
 * The only connection between a page frame and the app is one
 * `MessageChannel`. On the frame's `load` the host posts `{t: "hello"}`
 * with one port transferred (target `*`: the frame's origin is opaque),
 * and from then on listens only on its own port. Nothing here listens on
 * `window`, so a message the frame posts to its parent reaches no one.
 *
 * Every message from the frame is validated by shape and size before
 * anything reads it: a closed vocabulary, ids that must look like anchor
 * ids (and, where the host knows the page's anchors, be one of them),
 * strings capped. Anything else is dropped and counted. The host never
 * evaluates what the frame sends and never puts a frame string into HTML.
 */

const ID = /^[a-z][a-z0-9-]{0,39}$/;

/** The largest frame message read at all, in UTF-16 units of its JSON. A
 *  `ready` lists anchor ids (41 characters each at most); the rest are a
 *  few dozen bytes. */
export const MAX_MESSAGE = 16_384;
/** The kit caps an error message at this; the host caps it again. */
/** A resolved token block is a few KB (about sixty declarations). */
export const MAX_THEME_CSS = 32_768;
export const MAX_ERROR = 200;
/** Most anchors a `ready` may list. */
export const MAX_ANCHORS = 400;

export type FrameMsg =
  | { t: 'ready'; kit: string; anchors: string[] }
  | { t: 'beat' }
  | { t: 'error'; message: string }
  | { t: 'miss'; id: string }
  | { t: 'point'; id: string; how: 'tap' | 'select' }
  | { t: 'view'; id: string };

export type HostMsg =
  | { t: 'cue'; id: string; instant?: boolean }
  | { t: 'freeze' }
  | { t: 'thaw' }
  | { t: 'point-clear' }
  | { t: 'step'; d: 1 | -1 }
  /** the host's freshly resolved token block (`:root { … }`): the kit swaps
   *  it into the tokens stylesheet in place, so a theme change re-colours the
   *  page without reloading it (slide, highlight and scroll survive) */
  | { t: 'theme'; css: string };

const keysAre = (o: object, allowed: string[]) => Object.keys(o).every((k) => allowed.includes(k));

/**
 * A frame message, checked, or null. `allowed` is the page's anchor ids as
 * the Mac's manifest has them; when given, an id outside it is refused.
 */
export function validateFrameMsg(data: unknown, allowed?: ReadonlySet<string> | null): FrameMsg | null {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return null;
  let size = 0;
  try { size = JSON.stringify(data).length; } catch { return null; }
  if (size > MAX_MESSAGE) return null;
  const m = data as Record<string, unknown>;
  const known = (id: unknown): id is string =>
    typeof id === 'string' && ID.test(id) && (!allowed || allowed.has(id));
  switch (m.t) {
    case 'ready': {
      if (!keysAre(m, ['t', 'kit', 'anchors'])) return null;
      if (typeof m.kit !== 'string' || m.kit.length > 20) return null;
      if (!Array.isArray(m.anchors) || m.anchors.length > MAX_ANCHORS) return null;
      if (!m.anchors.every((a) => typeof a === 'string' && ID.test(a))) return null;
      const anchors = (m.anchors as string[]).filter((a) => !allowed || allowed.has(a));
      return { t: 'ready', kit: m.kit, anchors: [...new Set(anchors)] };
    }
    case 'beat':
      return keysAre(m, ['t']) ? { t: 'beat' } : null;
    case 'error':
      if (!keysAre(m, ['t', 'message']) || typeof m.message !== 'string') return null;
      return { t: 'error', message: m.message.slice(0, MAX_ERROR) };
    case 'miss':
      // a miss names an id the page does NOT have, so it is pattern-checked only
      if (!keysAre(m, ['t', 'id']) || typeof m.id !== 'string' || !ID.test(m.id)) return null;
      return { t: 'miss', id: m.id };
    case 'point':
      if (!keysAre(m, ['t', 'id', 'how']) || !known(m.id)) return null;
      if (m.how !== 'tap' && m.how !== 'select') return null;
      return { t: 'point', id: m.id, how: m.how };
    case 'view':
      if (!keysAre(m, ['t', 'id']) || !known(m.id)) return null;
      return { t: 'view', id: m.id };
    default:
      return null;
  }
}

/** A host message, checked before it is posted: the same closed vocabulary
 *  the kit's table answers. */
export function validHostMsg(m: HostMsg): boolean {
  switch (m.t) {
    case 'cue':
      return typeof m.id === 'string' && ID.test(m.id)
        && (m.instant === undefined || typeof m.instant === 'boolean');
    case 'step':
      return m.d === 1 || m.d === -1;
    case 'theme':
      return typeof m.css === 'string' && m.css.length <= MAX_THEME_CSS && m.css.startsWith(':root');
    case 'freeze': case 'thaw': case 'point-clear':
      return true;
    default:
      return false;
  }
}

export interface BridgeHandlers {
  onReady?(kit: string, anchors: string[]): void;
  onBeat?(): void;
  onError?(message: string): void;
  onMiss?(id: string): void;
  onPoint?(id: string, how: 'tap' | 'select'): void;
  onView?(id: string): void;
}

export interface PageBridge {
  /** Post to the kit. Before `ready` a message is not sent (the caller
   *  holds what it needs); returns whether it went. */
  post(msg: HostMsg): boolean;
  readonly ready: boolean;
  /** Frame messages refused so far. */
  readonly dropped: number;
  close(): void;
}

/**
 * Open the channel to a page frame that has just fired `load`. `target` is
 * the frame's `contentWindow`.
 */
export function connectPageFrame(
  target: Window,
  handlers: BridgeHandlers,
  allowed?: ReadonlySet<string> | null,
): PageBridge {
  const channel = new MessageChannel();
  const port = channel.port1;
  let ready = false;
  let dropped = 0;
  let closed = false;

  port.onmessage = (e: MessageEvent) => {
    if (closed) return;
    const msg = validateFrameMsg(e.data, allowed);
    if (!msg) { dropped += 1; return; }
    try {
      switch (msg.t) {
        case 'ready':
          if (ready) { dropped += 1; return; }    // one handshake per mount
          ready = true;
          handlers.onReady?.(msg.kit, msg.anchors);
          break;
        case 'beat': if (ready) handlers.onBeat?.(); break;
        case 'error': handlers.onError?.(msg.message); break;
        case 'miss': handlers.onMiss?.(msg.id); break;
        case 'point': handlers.onPoint?.(msg.id, msg.how); break;
        case 'view': handlers.onView?.(msg.id); break;
      }
    } catch {
      // a handler that throws is the host's bug, never the frame's door in
    }
  };
  try {
    target.postMessage({ t: 'hello' }, '*', [channel.port2]);
  } catch {
    closed = true;
  }

  return {
    post(msg) {
      if (closed || !ready || !validHostMsg(msg)) return false;
      try { port.postMessage(msg); return true; } catch { return false; }
    },
    get ready() { return ready; },
    get dropped() { return dropped; },
    close() {
      closed = true;
      try { port.close(); } catch { /* already gone */ }
    },
  };
}

/** Most `point` reports the host passes on in any one second (§5.4). */
export const MAX_POINTS_PER_S = 4;

/** A sliding one-second window: true while under `MAX_POINTS_PER_S`. */
export function pointLimiter(now: () => number = () => Date.now()): () => boolean {
  const recent: number[] = [];
  return () => {
    const t = now();
    while (recent.length && t - recent[0] >= 1000) recent.shift();
    if (recent.length >= MAX_POINTS_PER_S) return false;
    recent.push(t);
    return true;
  };
}
