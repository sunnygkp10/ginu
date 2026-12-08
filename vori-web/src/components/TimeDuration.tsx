/**
 * Generic hours + minutes duration picker — no seconds, no free text.
 * Two typeable, steppable segments (arrow keys or the +/- buttons).
 *
 * The canonical value is total minutes, clamped to `[minMinutes,
 * maxMinutes]` on every change. A segment never carries its own bound:
 * incrementing minutes past 59 or decrementing below 0 just moves the
 * total, and hours/minutes are re-derived from it (`Math.floor`/`%`) — so
 * rollover and borrow fall out of the same arithmetic as everything else,
 * rather than needing a separate carry step.
 */

import { useState } from 'react';
import { Minus, Plus } from 'lucide-react';
import { ICON } from './icons'
import './timeDuration.css';

function clampTotal(total: number, min: number, max: number): number {
  if (!Number.isFinite(total)) return min;
  return Math.min(max, Math.max(min, Math.round(total)));
}

function Segment({ label, value, display, ariaMax, onStep, onCommit, disabled }: {
  label: string;
  /** the raw number this segment shows, for aria-valuenow */
  value: number;
  /** the formatted text shown in the field (e.g. minutes zero-padded) */
  display: string;
  ariaMax: number;
  onStep: (delta: number) => void;
  onCommit: (parsed: number) => void;
  disabled: boolean;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const commit = () => {
    if (draft === null) return;
    const parsed = draft.trim() === '' ? 0 : Number(draft);
    if (Number.isFinite(parsed)) onCommit(parsed);
    setDraft(null);
  };
  return (
    <span className="vori-timeduration-segment">
      <button
        type="button"
        className="vori-timeduration-step"
        aria-label={`Decrease ${label}`}
        disabled={disabled}
        onClick={() => onStep(-1)}
      ><Minus size={ICON.inline} aria-hidden="true" /></button>
      <input
        type="text"
        inputMode="numeric"
        role="spinbutton"
        aria-label={label}
        aria-valuenow={value}
        aria-valuemin={0}
        aria-valuemax={ariaMax}
        className="vori-timeduration-input font-mono text-body"
        value={draft ?? display}
        disabled={disabled}
        onChange={(event) => setDraft(event.target.value.replace(/[^0-9]/g, ''))}
        onBlur={commit}
        onKeyDown={(event) => {
          if (event.key === 'Enter') { commit(); return; }
          if (event.key === 'ArrowUp') { event.preventDefault(); onStep(1); }
          if (event.key === 'ArrowDown') { event.preventDefault(); onStep(-1); }
        }}
      />
      <button
        type="button"
        className="vori-timeduration-step"
        aria-label={`Increase ${label}`}
        disabled={disabled}
        onClick={() => onStep(1)}
      ><Plus size={ICON.inline} aria-hidden="true" /></button>
    </span>
  );
}

export function TimeDuration({ id, totalMinutes, onChange, minMinutes, maxMinutes, disabled = false }: {
  /** prefixes each segment's aria-label, e.g. "Open" -> "Open hours" */
  id: string;
  totalMinutes: number;
  onChange: (totalMinutes: number) => void;
  minMinutes: number;
  maxMinutes: number;
  disabled?: boolean;
}) {
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  const set = (next: number) => onChange(clampTotal(next, minMinutes, maxMinutes));
  return (
    <span className="vori-timeduration">
      <span className="vori-timeduration-unit">
        <Segment
          label={`${id} hours`}
          value={hours}
          display={String(hours)}
          ariaMax={Math.ceil(maxMinutes / 60)}
          disabled={disabled}
          onStep={(delta) => set(totalMinutes + delta * 60)}
          onCommit={(parsed) => set(parsed * 60 + minutes)}
        />
        <span className="vori-timeduration-sep text-body text-fg-muted" aria-hidden="true">h</span>
      </span>
      <span className="vori-timeduration-unit">
        <Segment
          label={`${id} minutes`}
          value={minutes}
          display={String(minutes).padStart(2, '0')}
          ariaMax={59}
          disabled={disabled}
          onStep={(delta) => set(totalMinutes + delta)}
          onCommit={(parsed) => set(hours * 60 + parsed)}
        />
        <span className="vori-timeduration-sep text-body text-fg-muted" aria-hidden="true">m</span>
      </span>
    </span>
  );
}
