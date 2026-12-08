/**
 * Binary frame codec for shell byte streams (side-navigation design.md
 * §3): version byte, kind byte, shell-id length byte, shell id (utf-8),
 * then the raw payload. Base64-in-JSON was the alternative and costs 33%
 * plus escaping on a path that has to survive 170 MB/s bursts, for no
 * benefit — decoded frames hand their payload straight to `term.write`.
 *
 * `Connection` owns the socket; this module owns decode and the
 * `id -> handler` map, so a `LiveTerm` subscribes by shell id without
 * `Connection` knowing anything about terminals.
 */

const FRAME_VERSION = 0x01;

export const ShellFrameKind = {
  Output: 0x01,
  Input: 0x02,
  Repaint: 0x03,
  Seed: 0x04,
} as const;
export type ShellFrameKind = (typeof ShellFrameKind)[keyof typeof ShellFrameKind];

export interface ShellFrame {
  kind: ShellFrameKind;
  id: string;
  payload: Uint8Array;
}

export function encodeShellFrame(kind: ShellFrameKind, id: string, payload: Uint8Array): ArrayBuffer {
  const idBytes = new TextEncoder().encode(id);
  const buf = new Uint8Array(3 + idBytes.length + payload.length);
  buf[0] = FRAME_VERSION;
  buf[1] = kind;
  buf[2] = idBytes.length;
  buf.set(idBytes, 3);
  buf.set(payload, 3 + idBytes.length);
  return buf.buffer;
}

export function decodeShellFrame(data: ArrayBuffer): ShellFrame | null {
  const bytes = new Uint8Array(data);
  if (bytes.length < 3 || bytes[0] !== FRAME_VERSION) return null;
  const idLen = bytes[2];
  if (bytes.length < 3 + idLen) return null;
  const id = new TextDecoder().decode(bytes.subarray(3, 3 + idLen));
  const payload = bytes.subarray(3 + idLen);
  return { kind: bytes[1] as ShellFrameKind, id, payload };
}

type ShellFrameHandler = (frame: ShellFrame) => void;

const subscribers = new Map<string, ShellFrameHandler>();

/** One handler per shell id — a pane subscribes on attach, unsubscribes
 *  (the returned function) on detach. */
export function subscribeShell(id: string, handler: ShellFrameHandler): () => void {
  subscribers.set(id, handler);
  return () => {
    if (subscribers.get(id) === handler) subscribers.delete(id);
  };
}

/** Called from `Connection`'s `onmessage` for every ArrayBuffer frame. */
export function dispatchShellFrame(data: ArrayBuffer): void {
  const frame = decodeShellFrame(data);
  if (!frame) return;
  subscribers.get(frame.id)?.(frame);
}
