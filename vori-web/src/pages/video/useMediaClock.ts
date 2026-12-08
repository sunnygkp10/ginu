/**
 * The one clock of the video player: an <audio> element's own time.
 *
 * Everything on screen is read from `t` here, which is `currentTime` read
 * every animation frame while playing and on every media event otherwise.
 * A seek writes `currentTime` and reads it straight back, so the picture
 * moves in the same frame as the sound; speed is `playbackRate`, which the
 * browser applies to the very clock this reads. There is nothing else to
 * keep in step.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import type { RefObject } from 'react';

export interface MediaClock {
  t: number; playing: boolean; ended: boolean; rate: number;
  /** The element failed to load or play its source. */
  failed: boolean;
}

export interface MediaControls {
  play: () => Promise<boolean>;
  pause: () => void;
  seek: (t: number) => void;
  setRate: (r: number) => void;
}

const EVENTS_READ = ['timeupdate', 'seeking', 'seeked', 'ratechange', 'loadedmetadata', 'durationchange'];

export function useMediaClock(ref: RefObject<HTMLAudioElement | null>, duration: number): [MediaClock, MediaControls] {
  const [clock, setClock] = useState<MediaClock>({ t: 0, playing: false, ended: false, rate: 1, failed: false });
  const playing = useRef(false);

  const read = useCallback(() => {
    const a = ref.current;
    if (!a) return;
    setClock((c) => {
      const t = Number.isFinite(a.currentTime) ? a.currentTime : 0;
      const rate = a.playbackRate || 1;
      const ended = Boolean(a.ended);
      if (c.t === t && c.rate === rate && c.ended === ended && c.playing === playing.current) return c;
      return { ...c, t, rate, ended, playing: playing.current };
    });
  }, [ref]);

  useEffect(() => {
    const a = ref.current;
    if (!a) return undefined;
    let raf = 0;
    const loop = () => { read(); raf = requestAnimationFrame(loop); };
    const onPlay = () => {
      playing.current = true;
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(loop);
      read();
    };
    const onStop = () => { playing.current = false; cancelAnimationFrame(raf); read(); };
    const onError = () => { playing.current = false; setClock((c) => ({ ...c, playing: false, failed: true })); };
    a.addEventListener('play', onPlay);
    a.addEventListener('pause', onStop);
    a.addEventListener('ended', onStop);
    a.addEventListener('error', onError);
    for (const e of EVENTS_READ) a.addEventListener(e, read);
    return () => {
      cancelAnimationFrame(raf);
      a.removeEventListener('play', onPlay);
      a.removeEventListener('pause', onStop);
      a.removeEventListener('ended', onStop);
      a.removeEventListener('error', onError);
      for (const e of EVENTS_READ) a.removeEventListener(e, read);
    };
  }, [ref, read]);

  const controls: MediaControls = {
    play: async () => {
      const a = ref.current;
      if (!a) return false;
      try {
        await a.play();
        return true;
      } catch {
        // refused (autoplay policy, a source that would not load): stay paused
        playing.current = false;
        read();
        return false;
      }
    },
    pause: () => { ref.current?.pause(); },
    seek: (to: number) => {
      const a = ref.current;
      if (!a) return;
      const end = Number.isFinite(a.duration) && a.duration > 0 ? a.duration : duration;
      a.currentTime = Math.min(Math.max(to, 0), Math.max(end - 0.05, 0));
      read();
    },
    setRate: (r: number) => {
      const a = ref.current;
      if (!a) return;
      a.playbackRate = r;
      read();
    },
  };
  return [clock, controls];
}
