/**
 * An RTCDataChannel in the shape `Connection` drives (remote-web-ui R1):
 * the `Transport` seam from connection.ts, two lines of adaptation deep.
 * `send`, `onmessage` and `onclose` map straight across; `readyState`
 * differs only in vocabulary — the channel says 'open', a WebSocket says
 * 1 — and `Connection` makes exactly one comparison, against
 * `WebSocket.OPEN`, so the numbers are what this reports. Nothing here
 * interprets a byte: the state protocol goes through unchanged, and so do
 * the binary shell frames (the channel is set to `arraybuffer`).
 */

import type { Transport } from '../connection/connection';

/** What a received message weighed. A string is counted in UTF-16 code
 *  units rather than UTF-8 bytes — the state protocol is ASCII in all but
 *  transcript content, so the two agree closely enough for a flow-control
 *  window, and `TextEncoder` per frame at 12 Hz is not worth the exactness. */
function byteLength(data: unknown): number {
  if (typeof data === 'string') return data.length;
  if (data instanceof ArrayBuffer) return data.byteLength;
  return 0;
}

const READY: Record<RTCDataChannelState, number> = {
  connecting: WebSocket.CONNECTING,
  open: WebSocket.OPEN,
  closing: WebSocket.CLOSING,
  closed: WebSocket.CLOSED,
};

export class RtcDataChannelTransport implements Transport {
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;

  /** Cumulative bytes this transport has taken off the BULK channel
   *  (state-sync T8). The phone reports it back as `rx` and the Mac's
   *  sender uses it as the one real ack it has — the alternative, aiortc's
   *  `bufferedAmount`, is decremented when a message is chunked rather
   *  than sent and reads 0 with a thousand chunks still queued.
   *
   *  Bulk only: what rides the unreliable control channel never touched
   *  the stream the window is trying to bound. */
  private bulkBytes = 0;

  constructor(private readonly channel: RTCDataChannel,
              private readonly ctl?: RTCDataChannel | null) {
    channel.binaryType = 'arraybuffer';
    channel.onopen = (ev) => this.onopen?.(ev);
    channel.onmessage = (ev) => {
      this.bulkBytes += byteLength(ev.data);
      this.onmessage?.(ev);
    };
    channel.onclose = () => this.onclose?.(new CloseEvent('close'));
    channel.onerror = (ev) => this.onerror?.(ev);
    if (ctl) {
      ctl.binaryType = 'arraybuffer';
      // Same handler, deliberately: a pong is a pong whichever channel
      // carried it, and `Connection` has no business knowing which did.
      // Not counted into `bulkBytes` — see above.
      ctl.onmessage = (ev) => this.onmessage?.(ev);
      // No `onclose` wiring: the control channel dying is a fallback to
      // bulk, not a dropped connection, and reporting it as one is how
      // B3 turned a channel hiccup into a 37-second ICE rebuild.
    }
  }

  /** Bytes received on the bulk channel, for the `rx` report. */
  bytesReceived(): number {
    return this.bulkBytes;
  }

  /** A frame that is small, idempotent and time-sensitive: ping, `rx`,
   *  `link`. Uses the unreliable channel when the phone has one and falls
   *  back to bulk when it does not — an old Mac ignores the extra frame
   *  types and a new one does not care which channel they arrived on. */
  sendControl(data: string): void {
    if (this.ctl && this.ctl.readyState === 'open') {
      try {
        this.ctl.send(data);
        return;
      } catch {
        // fall through to bulk: a channel that closed between the check
        // and the send is not worth a second code path
      }
    }
    this.send(data);
  }

  get readyState(): number {
    return READY[this.channel.readyState];
  }

  send(data: string | ArrayBufferLike | Blob | ArrayBufferView): void {
    // RTCDataChannel.send has the same overloads as WebSocket.send minus
    // SharedArrayBuffer; the cast only widens the declared type.
    this.channel.send(data as string);
  }

  close(): void {
    this.channel.close();
  }
}
