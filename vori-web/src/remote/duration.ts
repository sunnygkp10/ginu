/**
 * The Settings-page half of `vori/remote/duration.py`'s grammar: what a
 * typed duration means, validated to the same harness rule (30 minutes to
 * 12 hours, `CFG.REMOTE_MIN_DURATION_S`/`MAX_DURATION_S`) before it ever
 * reaches the wire. The backend parser doesn't understand a combined
 * "1h30" — rather than widen it (a shared, tested module other callers
 * depend on) to match a form field, this always normalizes to whole
 * minutes (`"90m"`) before sending, which the backend's compact-number
 * grammar already accepts unchanged.
 */

export const MIN_MINUTES = 30;
export const MAX_MINUTES = 720; // 12h

export const RANGE_HINT = '30 minutes to 12 hours';

export const PRESETS: { label: string; minutes: number }[] = [
  { label: '30 min', minutes: 30 },
  { label: '1 h', minutes: 60 },
  { label: '2 h', minutes: 120 },
  { label: '4 h', minutes: 240 },
  { label: '8 h', minutes: 480 },
  { label: '12 h', minutes: 720 },
];

export interface DurationResult {
  minutes: number | null;
  error: string | null;
}

const HOURS_MINUTES_RE = /^(\d+)\s*h(?:ours?|rs?|r)?\s*(\d+)(?:\s*m(?:in(?:ute)?s?)?)?$/;
const COMPACT_RE = /^(\d+(?:\.\d+)?)\s*([a-z]+)$/;
const MINUTE_WORDS = new Set(['m', 'min', 'mins', 'minute', 'minutes']);
const HOUR_WORDS = new Set(['h', 'hr', 'hrs', 'hour', 'hours']);

/** `"45m"`, `"90 min"`, `"1h30"`, `"1h30m"`, `"3h"`, `"2 hours"` -> whole
 *  minutes, or an error naming why not — never throws. */
export function parseDuration(text: string): DurationResult {
  const raw = (text ?? '').trim().toLowerCase();
  if (!raw) return { minutes: null, error: null }; // empty: not yet typed, not an error

  const combined = HOURS_MINUTES_RE.exec(raw);
  if (combined) {
    const minutes = Number(combined[1]) * 60 + Number(combined[2]);
    return checkRange(minutes);
  }

  const compact = COMPACT_RE.exec(raw.replace(/\s+/g, ''));
  const spaced = !compact ? raw.split(/\s+/) : null;
  const [numberStr, unit] = compact
    ? [compact[1], compact[2]]
    : spaced && spaced.length === 2
      ? spaced
      : [null, null];

  if (numberStr === null || unit === null) {
    return { minutes: null, error: `couldn't read that — try "45m", "90 min", "1h30" or "3h"` };
  }
  const value = Number(numberStr);
  if (!Number.isFinite(value)) {
    return { minutes: null, error: `couldn't read that — try "45m", "90 min", "1h30" or "3h"` };
  }
  if (MINUTE_WORDS.has(unit)) return checkRange(Math.round(value));
  if (HOUR_WORDS.has(unit)) return checkRange(Math.round(value * 60));
  return { minutes: null, error: `unknown unit "${unit}" — use minutes or hours` };
}

function checkRange(minutes: number): DurationResult {
  if (minutes < MIN_MINUTES || minutes > MAX_MINUTES) {
    return { minutes: null, error: `remote sessions run ${RANGE_HINT}` };
  }
  return { minutes, error: null };
}

/** `90 -> "1h 30m"`, `60 -> "1h"`, `45 -> "45m"` — the reverse direction,
 *  for confirmations next to the duration picker. */
export function formatMinutes(minutes: number): string {
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  if (h && m) return `${h}h ${m}m`;
  if (h) return `${h}h`;
  return `${m}m`;
}

/** Always minutes, always inside `_MINUTE_WORDS` — the one shape every
 *  `/remote open`/`/remote extend` on the backend accepts unconditionally,
 *  regardless of which of the formats above the person actually typed. */
export function toBackendArg(minutes: number): string {
  return `${minutes}m`;
}
