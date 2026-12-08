/**
 * A moment read the way a person reads it: relative while it's recent
 * (`3m ago`, `2h ago`, `5d ago`), an absolute date once it's far enough
 * back that "ago" stops being useful. The one shared formatter — screens
 * used to each grow their own `ago()`; this is the one new callers reuse
 * instead of adding a fourth.
 */
/** A run-log timestamp as epoch milliseconds, whichever way the backend
 *  wrote it: an ISO string (trigger and hook runs) or epoch SECONDS as a
 *  number (workflow runs — `time.time()`). `new Date(seconds)` reads the
 *  number as milliseconds and lands 1970, so a number is
 *  always scaled. `null` for anything unreadable. */
export function stampMs(v?: string | number | null): number | null {
  if (v === null || v === undefined || v === '') return null;
  const ms = typeof v === 'number' ? v * 1000 : new Date(v).getTime();
  return Number.isFinite(ms) && ms > 0 ? ms : null;
}

export function ago(ts?: number): string {
  if (!ts) return '';
  const s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  if (s < 7 * 86400) return `${Math.floor(s / 86400)}d ago`;
  const d = new Date(ts * 1000);
  const sameYear = d.getFullYear() === new Date().getFullYear();
  return d.toLocaleDateString(undefined, sameYear
    ? { month: 'short', day: 'numeric' }
    : { month: 'short', day: 'numeric', year: 'numeric' });
}

/** A countdown read the way a person reads it: `90m -> "1h 30m left"`,
 *  `5m -> "5m left"`. The remote chip's own formatter, promoted here so
 *  Settings' active-connection block reads the same number the same way. */
export function remaining(s: number): string {
  const m = Math.floor(s / 60);
  const h = Math.floor(m / 60);
  return h > 0 ? `${h}h ${m % 60}m left` : `${m}m left`;
}

/** The weight-download disclosure (onboarding design §6): `0` reads as
 *  "0 MB" — a warm cache, or Phase 4's real prefetch not landed yet —
 *  never as an empty or missing line. Decimal (GB = 1e9 bytes), matching
 *  `huggingface_hub`'s own reporting. */
export function formatBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return '0 MB';
  const gb = bytes / 1_000_000_000;
  if (gb >= 1) return `${gb.toFixed(1)} GB`;
  return `${Math.max(1, Math.round(bytes / 1_000_000))} MB`;
}
