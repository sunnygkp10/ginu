/**
 * The playout clock (htmlpad §4.5): how far into the sentence being spoken
 * the sound the listener hears right now is.
 *
 * Desk: the Mac plays the audio and says where it is with `level.spoken`,
 * about twelve times a second. The clock is the last such sample plus the
 * time since it arrived, at rate 1, never running backwards within a
 * sentence — the karaoke's own number, interpolated between frames.
 *
 * Phone: the same estimate minus `J`, the playout lag the Mac's clock does
 * not see — the receiver's jitter-buffer delay plus an output allowance.
 * `level` rides the same peer connection as the audio, so the network
 * delay is common to both and is not added. Late is the safe direction: a
 * cue may fire after its word, never before it.
 *
 * Sentences are told apart by `conversation.speaking.n` (an old server
 * without it falls back to the sentence text), so a client can tell a new
 * sentence from the same one re-published.
 */
import { useConversation } from '../store/slices';
import { useLive } from '../store/live';

/** How far past its last sample the clock may run on its own. Frames are
 *  ~83 ms apart; past this the voice has stopped or the feed has, and an
 *  estimate that kept counting would fire cues for words nobody heard. */
export const MAX_EXTRAPOLATE_S = 0.25;
/** The output allowance when the browser does not report `outputLatency`. */
export const DEFAULT_OUTPUT_LATENCY_S = 0.04;
/** Jitter-buffer samples averaged into `J`. */
export const JITTER_WINDOW = 5;
/** A sample this far below the last one, same sentence, is a replay. */
const RESTART_S = 0.05;

export type SentenceKey = number | string;

export interface PlayoutClock {
  /** The sentence now being spoken (its `n`, or its text), or null. */
  setSentence(key: SentenceKey | null): void;
  /** One `level` frame: seconds into the current sentence, or null when
   *  the Mac is not speaking. */
  feed(spoken: number | null): void;
  /** Seconds into sentence `key` the listener is hearing now, or null when
   *  `key` is not the sentence playing or there is no sample yet. Can be
   *  below zero on the phone: the sentence has started but is not heard. */
  position(key: SentenceKey | null | undefined): number | null;
  /** The phone's playout lag, seconds; 0 at the desk. */
  setLag(seconds: number): void;
  lag(): number;
  /** Called after every change, for a runner that fires against it. */
  subscribe(fn: () => void): () => void;
}

export function createPlayoutClock(now: () => number = () => performance.now()): PlayoutClock {
  let key: SentenceKey | null = null;
  let sample: { spoken: number; at: number } | null = null;
  let floor = -Infinity;
  let lagS = 0;
  const subs = new Set<() => void>();
  const notify = () => subs.forEach((fn) => { try { fn(); } catch { /* a listener never stops the clock */ } });

  return {
    setSentence(next) {
      if (next === key) return;
      key = next;
      sample = null;
      floor = -Infinity;
      notify();
    },
    feed(spoken) {
      if (spoken == null || !Number.isFinite(spoken)) {
        sample = null;
        notify();
        return;
      }
      if (sample && spoken < sample.spoken - RESTART_S) floor = -Infinity; // replayed
      sample = { spoken, at: now() };
      notify();
    },
    position(asked) {
      if (asked == null || asked !== key || !sample) return null;
      const ran = Math.min(Math.max(0, (now() - sample.at) / 1000), MAX_EXTRAPOLATE_S);
      const p = Math.max(sample.spoken + ran - lagS, floor);
      floor = p;
      return p;
    },
    setLag(seconds) {
      lagS = Number.isFinite(seconds) && seconds > 0 ? seconds : 0;
      notify();
    },
    lag: () => lagS,
    subscribe(fn) {
      subs.add(fn);
      return () => { subs.delete(fn); };
    },
  };
}

/** Cumulative jitter-buffer counters from the phone's `inbound-rtp` row. */
export interface JitterStats {
  jitterBufferDelay?: number;
  jitterBufferEmittedCount?: number;
}

/**
 * `J` from the once-a-second `inbound-rtp` samples: the jitter-buffer
 * delay per emitted sample over each interval (Δdelay / Δcount), averaged
 * over the last `JITTER_WINDOW` intervals, plus the output allowance
 * (`AudioContext.outputLatency` where the browser reports it, else 40 ms).
 * Before there are two samples it is the allowance alone.
 */
export function createJitterEstimator() {
  let last: { delay: number; count: number } | null = null;
  const window: number[] = [];
  return {
    sample(stats: JitterStats, outputLatency?: number | null): number {
      const delay = stats.jitterBufferDelay;
      const count = stats.jitterBufferEmittedCount;
      if (typeof delay === 'number' && typeof count === 'number') {
        if (last && count > last.count && delay >= last.delay) {
          window.push((delay - last.delay) / (count - last.count));
          if (window.length > JITTER_WINDOW) window.shift();
        }
        last = { delay, count };
      }
      const jitter = window.length ? window.reduce((a, b) => a + b, 0) / window.length : 0;
      const out = typeof outputLatency === 'number' && Number.isFinite(outputLatency) && outputLatency > 0
        ? outputLatency : DEFAULT_OUTPUT_LATENCY_S;
      return jitter + out;
    },
    reset() {
      last = null;
      window.length = 0;
    },
  };
}

/** The one clock this page runs on, fed from the live stores. */
export const playoutClock = createPlayoutClock();

let wired = false;

/** The sentence key `speaking` names: `n`, or the text from a server too
 *  old to send it. */
export function sentenceKey(speaking: { text?: string; n?: number } | undefined): SentenceKey | null {
  if (!speaking || !speaking.text) return null;
  return typeof speaking.n === 'number' ? speaking.n : speaking.text;
}

/** Feed `playoutClock` from the `level` stream and `conversation.speaking`.
 *  Idempotent; the karaoke hook and the cue runner both call it. */
export function wirePlayoutClock(): void {
  if (wired) return;
  wired = true;
  const fromSpeaking = () => playoutClock.setSentence(
    sentenceKey(useConversation.getState().data?.speaking as { text?: string; n?: number } | undefined));
  fromSpeaking();
  useConversation.subscribe(fromSpeaking);
  let lastLevel = useLive.getState().level;
  useLive.subscribe((s) => {
    if (s.level === lastLevel) return;
    lastLevel = s.level;
    playoutClock.feed(s.level?.activity === 'speaking' ? s.level.spoken ?? null : null);
  });
}
