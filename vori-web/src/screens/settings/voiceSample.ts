import { useCallback, useEffect, useRef, useState } from 'react';
import { connection } from '../../connection/connection';

/** One voice preview at a time: idle → loading → playing ⇄ paused → idle.
 * The server generates the whole clip (the loading phase) and returns it; the
 * page plays the finished clip, so pause, resume and position are native. */
export type SamplePhase = 'loading' | 'playing' | 'paused';
export interface SampleState { voice: string; phase: SamplePhase; elapsed: number; duration: number }
export interface SampleError { voice: string; text: string }
type Player = Pick<HTMLAudioElement, 'play' | 'pause' | 'currentTime' | 'duration' | 'addEventListener' | 'removeEventListener' | 'src'>;
export type PlayerFactory = (src: string) => Player;
const defaultFactory: PlayerFactory = (src) => new Audio(src);
const TICK_MS = 100;
/** 44 bytes of PCM silence. Played inside the click so the element is unlocked
 * for the real clip, which only arrives after the server has rendered it. */
const SILENT = 'data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=';

/** Name the real failure; only NotAllowedError is a gesture/autoplay block. */
export function playFailure(e: unknown): string {
  const name = (e as { name?: string } | null)?.name;
  if (name === 'NotAllowedError') return 'Your browser blocked the sample. Click play again.';
  if (name === 'NotSupportedError') return 'Your browser could not decode the sample.';
  return `The sample could not be played${name ? ` (${name})` : ''}.`;
}

export function useVoiceSample(makePlayer: PlayerFactory = defaultFactory) {
  const [state, setState] = useState<SampleState | null>(null);
  const [error, setError] = useState<SampleError | null>(null);
  const audio = useRef<Player | null>(null);
  const token = useRef(0);
  const detach = useRef<(() => void) | null>(null);

  const release = useCallback(() => {
    detach.current?.(); detach.current = null;
    audio.current?.pause(); audio.current = null;
  }, []);
  const finish = useCallback((mine: number, failure?: SampleError) => {
    if (token.current !== mine) return;
    release(); setState(null); if (failure) setError(failure);
  }, [release]);
  useEffect(() => () => { token.current++; release(); }, [release]);

  const start = useCallback((voice: string) => {
    const mine = ++token.current;
    release(); setError(null); setState({ voice, phase: 'loading', elapsed: 0, duration: 0 });
    const fail = (text: string) => finish(mine, { voice, text });
    // Browsers only allow play() tied to the click. The clip arrives later, so
    // make and unlock the element now and give it the clip when it lands.
    let unlocked: Player | null = null;
    try { unlocked = makePlayer(SILENT); audio.current = unlocked; Promise.resolve(unlocked.play()).catch(() => {}); } catch { unlocked = null; }
    connection.act('play_sample', { voice }, (ok, why, data) => {
      if (token.current !== mine) return;
      if (!ok) return fail(why || 'Could not play this sample. Try again.');
      const clip = data as { wav_b64?: string; duration?: number } | null | undefined;
      // An older server plays on the host's speakers and sends no clip.
      if (!clip?.wav_b64) return finish(mine);
      const url = `data:audio/wav;base64,${clip.wav_b64}`;
      let player: Player;
      try {
        if (unlocked) { player = unlocked; player.src = url; } else player = makePlayer(url);
      } catch { return fail('This browser could not play the sample.'); }
      audio.current = player;
      const total = () => (clip.duration && clip.duration > 0 ? clip.duration : Number.isFinite(player.duration) ? player.duration : 0);
      const tick = () => setState((s) => (s && token.current === mine ? { ...s, elapsed: Math.min(player.currentTime, total() || player.currentTime), duration: total() } : s));
      const onEnded = () => finish(mine);
      const onError = () => fail('The sample could not be played.');
      player.addEventListener('ended', onEnded); player.addEventListener('error', onError);
      const timer = setInterval(tick, TICK_MS);
      detach.current = () => { clearInterval(timer); player.removeEventListener('ended', onEnded); player.removeEventListener('error', onError); };
      Promise.resolve(player.play()).then(
        () => { if (token.current === mine) setState({ voice, phase: 'playing', elapsed: 0, duration: total() }); },
        (e) => fail(playFailure(e)),
      );
    });
  }, [finish, makePlayer, release]);

  /** The button's click: play from idle, pause while playing, resume when paused. */
  const toggle = useCallback((voice: string) => {
    if (state?.voice === voice && state.phase === 'playing') { audio.current?.pause(); setState({ ...state, phase: 'paused' }); return; }
    if (state?.voice === voice && state.phase === 'paused') {
      const mine = token.current;
      Promise.resolve(audio.current?.play()).then(
        () => { if (token.current === mine) setState((s) => (s ? { ...s, phase: 'playing' } : s)); },
        (e) => finish(mine, { voice, text: playFailure(e) }),
      );
      return;
    }
    if (state?.voice === voice && state.phase === 'loading') return;
    start(voice);
  }, [finish, start, state]);

  return { state, error, toggle };
}
