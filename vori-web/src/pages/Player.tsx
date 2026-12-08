/**
 * The recorded explainer's player (htmlpad design 14.3, task 3E.2): the
 * stage slot and the transport row. The Mac plays the audio and owns the
 * clock; this is a remote control for it and draws what it publishes, so a
 * press only ever posts a `page.player` act and the glyph follows the
 * slice that comes back.
 *
 * The one local liberty is a 300 ms optimistic latch: a press shows its
 * result at once and holds it until the published state agrees or the
 * latch runs out, so a round trip does not flicker the glyph.
 *
 * `interrupted` — Ginu is answering something live — draws as paused, with
 * a hint that the recording will carry on. Colour and face come only from
 * the `--doc-*` and `--font-*` tokens; text is sized by role.
 */

import { useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { ChevronsLeft, ChevronsRight, Pause, Play, RotateCcw, RotateCw } from 'lucide-react';
import { ICON } from '../components/icons';
import { formatTime } from './StepList';
import { sendPlayer, usePlayer } from './usePlayer';
import { usePlayerTime } from './usePlayerTime';
import { SeekBar } from './SeekBar';

export interface Chapter { id: string; title: string; start: number }

/** How long a press keeps showing its own result before the published state is trusted. */
export const LATCH_MS = 300;
/** Back and forward skip this many seconds. */
export const SKIP_S = 5;
/** Previous chapter restarts the current one when more than this far in. */
export const RESTART_AFTER_S = 3;

/** Where "previous chapter" goes from time `t`: the current chapter's start
 *  when more than `RESTART_AFTER_S` into it, else the one before (the very
 *  first chapter restarts at its own start, or 0). */
export function previousChapterStart(chapters: Chapter[], t: number): number {
  const sorted = [...chapters].sort((a, b) => a.start - b.start);
  let k = -1;
  for (let i = 0; i < sorted.length; i++) if (sorted[i].start <= t) k = i;
  if (k < 0) return 0;
  if (t - sorted[k].start > RESTART_AFTER_S || k === 0) return sorted[k].start;
  return sorted[k - 1].start;
}

/** Where "next chapter" goes from time `t`, or null at the last one. */
export function nextChapterStart(chapters: Chapter[], t: number): number | null {
  const later = chapters.filter((c) => c.start > t).sort((a, b) => a.start - b.start);
  return later.length ? later[0].start : null;
}

const BTN = 'vori-tap-min flex h-11 min-w-11 cursor-pointer items-center justify-center border-0 bg-transparent p-0 '
  + 'disabled:cursor-not-allowed';

function Btn({ label, onClick, disabled, children, testid }: {
  label: string; onClick: () => void; disabled?: boolean; children: ReactNode; testid?: string;
}) {
  return (
    <button
      type="button" className={BTN} aria-label={label} title={label}
      data-testid={testid} disabled={disabled} onClick={onClick}
      style={{ color: disabled ? 'var(--doc-ink-muted)' : 'var(--doc-ink)', opacity: disabled ? 0.5 : 1 }}
    >
      {children}
    </button>
  );
}

export function Player({ stage, chapters = [], pageId }: {
  /** The page frame goes here. */
  stage?: ReactNode;
  chapters?: Chapter[];
  /** The page this player sits on. The Mac holds one recording at a time;
   *  when it is another page's, this page is just a page and gets no controls. */
  pageId?: string;
}) {
  const loaded = usePlayer();
  const slot = loaded && (pageId === undefined || loaded.id === pageId) ? loaded : null;
  const live = usePlayerTime(slot?.duration);
  const [latch, setLatch] = useState<{ playing: boolean; at: number } | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  // the published state taking over from the latch, or the latch expiring
  const published = slot?.state === 'playing';
  useEffect(() => { setLatch((l) => (l && l.playing === published ? null : l)); }, [published]);
  useEffect(() => () => { if (timer.current) clearTimeout(timer.current); }, []);

  if (!slot) return <div data-player="empty">{stage}</div>;

  const showPlaying = latch ? latch.playing : published;
  const hold = (playing: boolean) => {
    setLatch({ playing, at: Date.now() });
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => setLatch(null), LATCH_MS);
  };
  const t = live ?? slot.t;
  const seek = (to: number) => sendPlayer('seek', Math.min(Math.max(to, 0), slot.duration), slot.id);
  const toggle = () => {
    hold(!showPlaying);
    sendPlayer(showPlaying ? 'pause' : 'play', undefined, slot.id);
  };
  const next = nextChapterStart(chapters, t);

  return (
    <div data-player={slot.state} className="flex w-full flex-col"
      style={{ color: 'var(--doc-ink)', fontFamily: 'var(--font-label)' }}>
      <div data-testid="player-stage">{stage}</div>
      <SeekBar t={t} duration={slot.duration} chapters={chapters} onSeek={seek} step={SKIP_S} />
      <div className="flex flex-wrap items-center justify-center gap-xs py-xs" role="group" aria-label="Recording controls">
        <Btn label="Previous chapter" testid="prev-chapter"
          onClick={() => seek(previousChapterStart(chapters, t))} disabled={!chapters.length}>
          <ChevronsLeft size={ICON.nav} aria-hidden />
        </Btn>
        <Btn label={`Back ${SKIP_S} seconds`} testid="back" onClick={() => seek(t - SKIP_S)}>
          <RotateCcw size={ICON.nav} aria-hidden />
        </Btn>
        <Btn label={showPlaying ? 'Pause' : slot.state === 'ended' ? 'Replay' : 'Play'} testid="toggle" onClick={toggle}>
          {showPlaying ? <Pause size={ICON.nav} aria-hidden /> : <Play size={ICON.nav} aria-hidden />}
        </Btn>
        <Btn label={`Forward ${SKIP_S} seconds`} testid="forward" onClick={() => seek(t + SKIP_S)}>
          <RotateCw size={ICON.nav} aria-hidden />
        </Btn>
        <Btn label="Next chapter" testid="next-chapter" disabled={next == null}
          onClick={() => next != null && seek(next)}>
          <ChevronsRight size={ICON.nav} aria-hidden />
        </Btn>
        <span className="text-body" data-testid="readout" style={{ fontVariantNumeric: 'tabular-nums', color: 'var(--doc-ink-muted)' }}>
          {formatTime(t)} / {formatTime(slot.duration)}
        </span>
      </div>
      {slot.state === 'interrupted' ? (
        <p className="text-body m-0 text-center" data-testid="hint" style={{ color: 'var(--doc-ink-muted)' }}>
          Ginu is answering — the recording will carry on.
        </p>
      ) : null}
    </div>
  );
}

export default Player;
