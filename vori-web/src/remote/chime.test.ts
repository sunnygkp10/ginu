/**
 * `synthesizeChime` is the testable seam: pure PCM-in-a-Blob, no playback.
 * Falling vs rising is checked by zero-crossing rate per note — a 660 Hz
 * tone crosses zero roughly 1.5x as often as a 440 Hz tone over the same
 * 110 ms window — rather than by pitch-detecting the audio.
 */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import {
  CHIME_MIN_INTERVAL_MS,
  chimeSessionEnded,
  dropChime,
  nudgeChime,
  returnChime,
  setMuteBy,
  synthesizeChime,
} from './chime';
import { setSpeakerMuted } from './rtc';

const SAMPLE_RATE = 44_100;
const NOTE_MS = 110;
const GAP_MS = 40;
const NOTE_SAMPLES = Math.round((NOTE_MS / 1000) * SAMPLE_RATE);
const GAP_SAMPLES = Math.round((GAP_MS / 1000) * SAMPLE_RATE);

async function pcmFromWav(blob: Blob): Promise<Int16Array> {
  const buffer = await blob.arrayBuffer();
  // 44-byte WAV header precedes the 16-bit PCM data.
  return new Int16Array(buffer.slice(44));
}

function zeroCrossings(samples: Int16Array, start: number, length: number): number {
  let crossings = 0;
  let prevSign = Math.sign(samples[start]);
  for (let i = start + 1; i < start + length; i++) {
    const sign = Math.sign(samples[i]);
    if (sign !== 0 && sign !== prevSign && prevSign !== 0) crossings++;
    if (sign !== 0) prevSign = sign;
  }
  return crossings;
}

beforeEach(() => {
  setSpeakerMuted(false);
  setMuteBy('');
  chimeSessionEnded(); // the pairing state is module-level; leftovers must not leak in
});

afterEach(() => {
  setSpeakerMuted(false);
});

describe('synthesizeChime', () => {
  test('drop and return produce distinct audio', async () => {
    const drop = await pcmFromWav(synthesizeChime('drop'));
    const ret = await pcmFromWav(synthesizeChime('return'));
    expect(drop.length).toBe(ret.length);
    expect(Array.from(drop)).not.toEqual(Array.from(ret));
  });

  test('drop falls: the first note is higher-pitched than the second', async () => {
    const samples = await pcmFromWav(synthesizeChime('drop'));
    const firstNote = zeroCrossings(samples, 0, NOTE_SAMPLES);
    const secondNote = zeroCrossings(samples, NOTE_SAMPLES + GAP_SAMPLES, NOTE_SAMPLES);
    expect(firstNote).toBeGreaterThan(secondNote);
  });

  test('return rises: the first note is lower-pitched than the second', async () => {
    const samples = await pcmFromWav(synthesizeChime('return'));
    const firstNote = zeroCrossings(samples, 0, NOTE_SAMPLES);
    const secondNote = zeroCrossings(samples, NOTE_SAMPLES + GAP_SAMPLES, NOTE_SAMPLES);
    expect(firstNote).toBeLessThan(secondNote);
  });

  test('synthesis is memoised, not regenerated per call', () => {
    expect(synthesizeChime('drop')).toBe(synthesizeChime('drop'));
  });
});

describe('speaker mute', () => {
  test('both chimes are silent while the speaker is muted', () => {
    const playSpy = vi.spyOn(window.HTMLMediaElement.prototype, 'play').mockResolvedValue();
    setSpeakerMuted(true);

    dropChime();
    returnChime();

    expect(playSpy).not.toHaveBeenCalled();
    playSpy.mockRestore();
  });

  test('unmuted, both chimes play', () => {
    const playSpy = vi.spyOn(window.HTMLMediaElement.prototype, 'play').mockResolvedValue();
    setSpeakerMuted(false);

    dropChime();
    returnChime();

    expect(playSpy).toHaveBeenCalledTimes(2);
    playSpy.mockRestore();
  });
});

/**
 * The rate limit (§4.7). Every assertion here is a count of sounds a person
 * in a car would hear, taken immediately after the call that would have
 * made one — so which call sounded is pinned, not just how many did.
 *
 * The clock is `Date.now()`, faked here the way `postmortem.test.ts` fakes
 * it, because the floor between drops is a wall-clock minute.
 */
describe('rate limit and pairing', () => {
  const spyPlay = () =>
    vi.spyOn(window.HTMLMediaElement.prototype, 'play').mockResolvedValue();
  let playSpy: ReturnType<typeof spyPlay>;
  /** How many sounds have come out of the phone so far. */
  const heard = () => playSpy.mock.calls.length;

  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(0);
    playSpy = spyPlay();
  });

  afterEach(() => {
    playSpy.mockRestore();
    vi.useRealTimers();
  });

  test('a storm inside one minute yields exactly one pair', () => {
    dropChime();
    expect(heard()).toBe(1);
    vi.setSystemTime(2_300); // the measured median rebuild
    returnChime();
    expect(heard()).toBe(2);

    // A second drop 40 s later — the measured median peer lifetime — and its
    // return: both silent. Without this it is a beep every 21 seconds.
    vi.setSystemTime(42_600);
    dropChime();
    expect(heard()).toBe(2);
    vi.setSystemTime(44_900);
    returnChime();
    expect(heard()).toBe(2);
  });

  test('a suppressed drop suppresses its own return — the pair is atomic', () => {
    dropChime();
    returnChime();
    expect(heard()).toBe(2);

    vi.setSystemTime(30_000);
    dropChime();
    vi.setSystemTime(31_000);
    returnChime();
    expect(heard()).toBe(2);
  });

  test('the next drop after the floor sounds again', () => {
    dropChime();
    returnChime();
    expect(heard()).toBe(2);

    vi.setSystemTime(CHIME_MIN_INTERVAL_MS);
    dropChime();
    expect(heard()).toBe(3);
    returnChime();
    expect(heard()).toBe(4);
  });

  test('a return with no drop chime before it is silent', () => {
    returnChime();
    expect(heard()).toBe(0);
  });

  test('a second return does not sound twice', () => {
    dropChime();
    returnChime();
    expect(heard()).toBe(2);

    returnChime();
    expect(heard()).toBe(2);
  });

  test('a return is owed however long the freeze lasts', () => {
    dropChime();
    expect(heard()).toBe(1);

    vi.setSystemTime(30 * 60_000); // half an hour in a tunnel
    returnChime();
    expect(heard()).toBe(2);
  });

  test('a drop silenced by the speaker mute never earns a rising tone', () => {
    setSpeakerMuted(true);
    dropChime();
    expect(heard()).toBe(0);

    // The user unmutes mid-freeze. The return must stay silent: the user never heard
    // the fall, so a rise would be a promise about a drop the user never knew of.
    setSpeakerMuted(false);
    vi.setSystemTime(5_000);
    returnChime();
    expect(heard()).toBe(0);
  });

  test('a return silenced by the speaker mute closes the pair', () => {
    dropChime();
    expect(heard()).toBe(1);

    setSpeakerMuted(true);
    vi.setSystemTime(3_000);
    returnChime();
    expect(heard()).toBe(1);

    setSpeakerMuted(false);
    returnChime();
    expect(heard()).toBe(1);
  });

  test('a deliberate end leaves nothing owed to the next session', () => {
    dropChime();
    expect(heard()).toBe(1);

    chimeSessionEnded();
    returnChime();
    expect(heard()).toBe(1);

    // And the new session's first drop is not rationed by the old one's.
    vi.setSystemTime(5_000);
    dropChime();
    expect(heard()).toBe(2);
  });
});

describe('who muted the user', () => {
  const spyPlay = () => vi.spyOn(window.HTMLMediaElement.prototype, 'play').mockResolvedValue();

  test('the nudge is its own sound, not either of the pair', async () => {
    const nudge = Array.from(await pcmFromWav(synthesizeChime('nudge')));
    expect(nudge).not.toEqual(Array.from(await pcmFromWav(synthesizeChime('drop'))));
    expect(nudge).not.toEqual(Array.from(await pcmFromWav(synthesizeChime('return'))));
  });

  test('the nudge is quieter than the pair', async () => {
    const peak = (a: Int16Array) => a.reduce((m, v) => Math.max(m, Math.abs(v)), 0);
    expect(peak(await pcmFromWav(synthesizeChime('nudge'))))
      .toBeLessThan(peak(await pcmFromWav(synthesizeChime('drop'))));
  });

  test('a mute the user chose: nothing ever sounds — not the nudge, not the pair', () => {
    const playSpy = spyPlay();
    setMuteBy('user');
    nudgeChime();
    dropChime();
    returnChime();
    expect(playSpy).not.toHaveBeenCalled();
    playSpy.mockRestore();
  });

  test('nobody muted: the nudge has nothing to say', () => {
    const playSpy = spyPlay();
    setMuteBy('');
    nudgeChime();
    expect(playSpy).not.toHaveBeenCalled();
    playSpy.mockRestore();
  });

  test('an automatic mute: the nudge plays, and so does the pair', () => {
    const playSpy = spyPlay();
    setMuteBy('auto');
    nudgeChime();
    dropChime();
    returnChime();
    expect(playSpy).toHaveBeenCalledTimes(3);
    playSpy.mockRestore();
  });

  test('an unknown value from a newer engine reads as nobody, never as auto', () => {
    const playSpy = spyPlay();
    setMuteBy('something-new');
    nudgeChime();
    expect(playSpy).not.toHaveBeenCalled();
    playSpy.mockRestore();
  });
});
