/**
 * SLIDER: the one range control. A native `<input type="range">` (keyboard,
 * touch and screen readers for free) drawn once in `slider.css`; a screen
 * passes the range and a value, never its own track or thumb. `min`, `max`
 * and `step` snap the value; the filled part of the track follows it.
 * `format` is the spoken/visible value (aria-valuetext).
 */

import './slider.css';

export function Slider({ value, onChange, min, max, step, label, format, disabled, className = '' }: {
  value: number;
  onChange: (value: number) => void;
  min: number;
  max: number;
  step: number;
  /** accessible name */
  label: string;
  format?: (value: number) => string;
  disabled?: boolean;
  className?: string;
}) {
  const fill = max > min ? ((value - min) / (max - min)) * 100 : 0;
  return (
    <input
      type="range"
      className={`vori-slider ${className}`.trim()}
      style={{ '--fill': `${fill}%` } as React.CSSProperties}
      min={min} max={max} step={step} value={value} disabled={disabled}
      aria-label={label}
      aria-valuetext={format ? format(value) : undefined}
      onChange={(e) => onChange(Number(e.currentTarget.value))}
    />
  );
}
