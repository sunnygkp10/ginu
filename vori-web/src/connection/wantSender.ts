/**
 * The `want` frame's sender (on-demand remote design §2.2, §4).
 *
 * `want` replaces the whole interest set every time, so a lost or repeated
 * frame can neither leak nor orphan a subscription: the newest `seq` wins
 * on the Mac. It rides the ordered bulk channel (a lost one would leave a
 * screen empty), the Mac answers `want_ack {seq}`, and an unanswered one is
 * sent again — as a NEW seq, because a server that already applied the
 * first would ignore a repeat of it.
 *
 * Only a server that advertised `features: ["scoped"]` is ever sent one.
 * An older server would just log "dropped unknown message type", and the
 * client's whole job against it is to stay quiet and take push-everything.
 */

export interface WantSet {
  /** slices beyond the always-on set */
  slices: string[];
  tails: { label: string; prio: 'focus' | 'prefetch' }[];
  visible: boolean;
}

export type WantFrame = WantSet & { type: 'want'; seq: number };

/** how long a `want` waits for its ack before being sent again */
export const WANT_ACK_MS = 3000;
/** give up re-sending after this many tries; a reconnect starts over */
const MAX_TRIES = 5;

export class WantSender {
  private seq = 0;
  private current: WantSet | null = null;
  private lastJson = '';
  private scoped = false;
  private waitingFor: number | null = null;
  private tries = 0;
  private timer: ReturnType<typeof setTimeout> | null = null;

  /** frames sent and not yet acked, newest last — what an ack refers to */
  private outstanding = new Map<number, WantFrame>();

  /** `send` returns false when the link is not open (nothing left);
   *  `onSent`/`onAck` observe each frame that left and each one answered */
  constructor(
    private send: (frame: WantFrame) => boolean,
    private hooks: { onSent?: (f: WantFrame) => void; onAck?: (f: WantFrame) => void } = {},
  ) {}

  /** the interest set the screen wants now; sent if the server is scoped */
  set(want: WantSet): void {
    const json = JSON.stringify(want);
    if (json === this.lastJson) return;
    this.lastJson = json;
    this.current = want;
    if (this.scoped) this.emit();
  }

  /** what the latest `hello` said; true sends the held set at once */
  setScoped(on: boolean): void {
    this.scoped = on;
    if (!on) this.stop();
    else if (this.current) this.emit();
  }

  /** the set to carry inside the next `have`, when the server is known to
   *  be scoped from a previous hello (the first connect cannot know) */
  forHave(): WantFrame | null {
    if (!this.scoped || !this.current) return null;
    const frame: WantFrame = { type: 'want', seq: ++this.seq, ...this.current };
    this.hooks.onSent?.(frame);
    return frame;
  }

  ack(seq: number): void {
    const frame = this.outstanding.get(seq);
    if (frame) this.hooks.onAck?.(frame);
    if (this.waitingFor !== null && seq >= this.waitingFor) this.stop();
  }

  /** the link ended: nothing outstanding survives it, and the next `have`
   *  carries the set again */
  closed(): void { this.stop(); }

  private stop(): void {
    this.waitingFor = null;
    this.tries = 0;
    this.outstanding.clear();
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
  }

  private emit(): void {
    if (!this.current) return;
    if (this.timer) clearTimeout(this.timer);
    const seq = ++this.seq;
    const frame: WantFrame = { type: 'want', seq, ...this.current };
    if (!this.send(frame)) { this.stop(); return; }
    this.outstanding.set(seq, frame);
    this.hooks.onSent?.(frame);
    this.waitingFor = seq;
    this.tries += 1;
    this.timer = setTimeout(() => {
      this.timer = null;
      if (this.waitingFor === null) return;
      if (this.tries >= MAX_TRIES) { this.stop(); return; }
      this.emit();
    }, WANT_ACK_MS);
  }
}
