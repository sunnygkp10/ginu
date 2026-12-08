/**
 * Captions for the recorded explainer (htmlpad design 14.3, task 3E.4): the
 * sentence Ginu is speaking, with the same word-clock highlight the
 * conversation uses (`useKaraokeChars`, off `speaking.cues` and the level
 * feed's `spoken`). Shown only while the player is `playing` — while Ginu
 * answers live the player is `interrupted` and the conversation carries
 * that speech, so this area is empty. The toggle is remembered per device.
 */

import { useCallback, useState } from 'react';
import { Captions as CaptionsIcon } from 'lucide-react';
import { ICON } from '../components/icons';
import { useKaraokeChars } from '../screens/home/useKaraokeChars';
import { useConversation } from '../store/slices';
import { usePlayer } from './usePlayer';

export const CAPTIONS_KEY = 'vori.player.captions';

/** The per-device preference; on unless the user turned it off. Storage that
 *  throws (private mode) just means it is not remembered. */
export function useCaptionsPref(): [boolean, (on: boolean) => void] {
  const [on, setOn] = useState(() => {
    try { return window.localStorage.getItem(CAPTIONS_KEY) !== 'off'; } catch { return true; }
  });
  const set = useCallback((v: boolean) => {
    setOn(v);
    try { window.localStorage.setItem(CAPTIONS_KEY, v ? 'on' : 'off'); } catch { /* not remembered */ }
  }, []);
  return [on, set];
}

export function CaptionsToggle({ on, onChange }: { on: boolean; onChange: (on: boolean) => void }) {
  return (
    <button
      type="button" aria-pressed={on} aria-label="Captions" title="Captions"
      onClick={() => onChange(!on)}
      className="vori-tap-min flex h-11 min-w-11 cursor-pointer items-center justify-center border-0 bg-transparent p-0"
      style={{ color: on ? 'var(--doc-heading)' : 'var(--doc-ink-muted)' }}
    >
      <CaptionsIcon size={ICON.nav} aria-hidden />
    </button>
  );
}

function Line({ text, cues, n }: { text: string; cues?: unknown[]; n?: number }) {
  const chars = useKaraokeChars(text, cues, n);
  return (
    <p className="text-body m-0 text-center" data-testid="caption-line"
      style={{ fontFamily: 'var(--font-prose)', color: 'var(--doc-ink-muted)' }}>
      <span data-testid="caption-lit" style={{ color: 'var(--doc-ink)' }}>{text.slice(0, chars)}</span>
      <span data-testid="caption-rest">{text.slice(chars)}</span>
    </p>
  );
}

export function Captions({ enabled = true }: { enabled?: boolean }) {
  const slot = usePlayer();
  const speaking = useConversation((s) => s.data.speaking);
  const text = (speaking?.text ?? '').trim();
  // the area stays mounted (and sized) so the stage does not jump as sentences come and go
  const show = enabled && slot?.state === 'playing' && text !== '';
  return (
    <div className="min-h-11 w-full" data-testid="captions" aria-live="off">
      {show ? <Line text={text} cues={speaking?.cues} n={speaking?.n} /> : null}
    </div>
  );
}

export default Captions;
