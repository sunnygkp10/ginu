/**
 * The seek bar (htmlpad design 14.3, task 3E.3): a track with the played
 * part filled and a tick per chapter. Hovering or dragging names the
 * chapter under the pointer. A drag is previewed locally and sends exactly
 * one seek on release; a keyboard step sends one per press. Colour from the
 * `--doc-*` tokens only.
 */

import { useRef, useState } from 'react';
import type { KeyboardEvent, PointerEvent } from 'react';
import { formatTime } from './StepList';
import type { Chapter } from './Player';

/** The chapter holding time `t`, or null before the first. */
export function chapterAt(chapters: Chapter[], t: number): Chapter | null {
  let hit: Chapter | null = null;
  for (const c of [...chapters].sort((a, b) => a.start - b.start)) if (c.start <= t) hit = c;
  return hit;
}

export function SeekBar({ t, duration, chapters = [], onSeek, step = 5 }: {
  t: number; duration: number; chapters?: Chapter[];
  /** Called once per completed drag, click or key press. */
  onSeek: (to: number) => void;
  step?: number;
}) {
  const track = useRef<HTMLDivElement>(null);
  const [drag, setDrag] = useState<number | null>(null);
  const [hover, setHover] = useState<number | null>(null);
  const dur = duration > 0 ? duration : 1;

  const at = (clientX: number): number => {
    const r = track.current?.getBoundingClientRect();
    if (!r || r.width <= 0) return 0;
    return Math.min(Math.max((clientX - r.left) / r.width, 0), 1) * dur;
  };
  const shown = drag ?? t;
  const probe = drag ?? hover;
  const title = probe != null ? chapterAt(chapters, probe)?.title : undefined;

  const down = (e: PointerEvent) => {
    track.current?.setPointerCapture?.(e.pointerId);
    setDrag(at(e.clientX));
  };
  const move = (e: PointerEvent) => {
    if (drag != null) setDrag(at(e.clientX));
    else setHover(at(e.clientX));
  };
  const up = (e: PointerEvent) => {
    if (drag == null) return;
    const to = at(e.clientX);
    setDrag(null);
    onSeek(to);
  };
  const key = (e: KeyboardEvent) => {
    if (e.shiftKey) return;   // Shift+arrow is the video player's chapter key
    const d = e.key === 'ArrowRight' || e.key === 'ArrowUp' ? step
      : e.key === 'ArrowLeft' || e.key === 'ArrowDown' ? -step : 0;
    if (!d) return;
    e.preventDefault();
    onSeek(Math.min(Math.max(t + d, 0), dur));
  };

  return (
    <div className="relative w-full" data-seek-bar="">
      {probe != null ? (
        <div className="text-body absolute bottom-full left-0 pb-2xs" data-testid="seek-tip"
          style={{ left: `${(probe / dur) * 100}%`, transform: 'translateX(-50%)', color: 'var(--doc-heading)', whiteSpace: 'nowrap', fontFamily: 'var(--font-label)' }}>
          {title ? `${title} · ` : ''}{formatTime(probe)}
        </div>
      ) : null}
      <div
        ref={track} role="slider" tabIndex={0} aria-label="Seek"
        aria-valuemin={0} aria-valuemax={Math.round(dur)} aria-valuenow={Math.round(shown)}
        aria-valuetext={`${formatTime(shown)} of ${formatTime(dur)}`}
        data-testid="seek-track"
        onPointerDown={down} onPointerMove={move} onPointerUp={up}
        onPointerLeave={() => setHover(null)} onKeyDown={key}
        className="relative flex h-11 w-full cursor-pointer items-center"
        style={{ touchAction: 'none' }}
      >
        <div className="relative h-1 w-full" style={{ background: 'var(--doc-rule)' }}>
          <div data-testid="seek-fill" className="absolute left-0 top-0 h-full"
            style={{ width: `${Math.min(shown / dur, 1) * 100}%`, background: 'var(--doc-quote-bar)' }} />
          {chapters.map((c) => (
            <span key={c.id} data-testid="seek-tick" aria-hidden
              className="absolute top-0 h-full"
              style={{ left: `${Math.min(c.start / dur, 1) * 100}%`, width: '2px', background: 'var(--doc-ink-muted)' }} />
          ))}
        </div>
      </div>
    </div>
  );
}

export default SeekBar;
