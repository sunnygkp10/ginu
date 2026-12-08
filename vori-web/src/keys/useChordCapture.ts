import { useEffect, useRef, useState } from 'react';
import { chordFromEvent, type Platform } from './chord';
import { dispatcher } from './dispatch';

/**
 * Capture mode for the shortcut editor. While `active`, the dispatcher is
 * paused — so the chord being recorded cannot also run its current action —
 * and the next complete chord is reported. A lone Escape cancels, a lone
 * Backspace clears (unbinds); neither can therefore be recorded as a binding on
 * its own. `held` is the modifiers currently down, for the live preview.
 */
export function useChordCapture(
  active: boolean, platform: Platform,
  on: { chord: (chord: string) => void; clear: () => void; cancel: () => void },
): string[] {
  const [held, setHeld] = useState<string[]>([]);
  const latest = useRef(on);
  latest.current = on;
  useEffect(() => {
    if (!active) { setHeld([]); return undefined; }
    const resume = dispatcher.pause();
    const down = (e: KeyboardEvent) => {
      e.preventDefault();
      e.stopPropagation();
      if (e.isComposing || e.repeat) return;
      const plain = !e.ctrlKey && !e.altKey && !e.shiftKey && !e.metaKey;
      if (plain && e.code === 'Escape') return latest.current.cancel();
      if (plain && e.code === 'Backspace') return latest.current.clear();
      const chord = chordFromEvent(e, platform);
      if (chord) return latest.current.chord(chord);
      setHeld([e.ctrlKey && 'Ctrl', e.altKey && 'Alt', e.shiftKey && 'Shift', e.metaKey && 'Meta']
        .filter((m): m is string => !!m));
    };
    const up = (e: KeyboardEvent) => {
      setHeld([e.ctrlKey && 'Ctrl', e.altKey && 'Alt', e.shiftKey && 'Shift', e.metaKey && 'Meta']
        .filter((m): m is string => !!m));
    };
    window.addEventListener('keydown', down, true);
    window.addEventListener('keyup', up, true);
    return () => {
      window.removeEventListener('keydown', down, true);
      window.removeEventListener('keyup', up, true);
      resume();
    };
  }, [active, platform]);
  return held;
}
