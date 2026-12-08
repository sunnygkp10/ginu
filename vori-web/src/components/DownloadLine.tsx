/**
 * The model-download line (onboarding design §6, ON-9).
 *
 * One line, one component, two homes: under the greeting on the home
 * landing, and in the onboarding screens' footer. They say the same
 * thing because they read the same field — `session.weights`, which the
 * session publishes at 4 Hz while `vori/inference/weights.py` runs.
 *
 * It renders nothing at all when there is nothing to say: a warm cache,
 * a finished download, or a backend older than this field. A line that
 * said "0 MB downloaded" on every launch forever would be worse than no
 * line, and `weights` is read guarded for the same reason every other
 * additive slice field is.
 */

import { useSession } from '../store/slices';

/** Bytes, the way a person reads a download. */
export function bytes(n: number): string {
  if (!Number.isFinite(n) || n <= 0) return '0 MB';
  if (n >= 1e9) return `${(n / 1e9).toFixed(1)} GB`;
  if (n >= 1e6) return `${Math.round(n / 1e6)} MB`;
  return `${Math.max(1, Math.round(n / 1e3))} KB`;
}

/** Seconds, rounded the way a wait is described rather than measured. */
export function eta(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return '';
  if (seconds < 45) return 'less than a minute';
  const mins = Math.round(seconds / 60);
  if (mins < 60) return `about ${mins} min`;
  return `about ${Math.round(mins / 60)} h`;
}

/** What the line says, or '' when it should not be drawn. */
export function downloadText(w: {
  stage?: string; done?: number; total?: number; eta_s?: number;
  total_bytes?: number; error?: string;
} | undefined | null): string {
  const stage = w?.stage ?? '';
  if (stage === 'error') {
    return `speech models didn't download — ${w?.error || 'no connection'}. ` +
      'Text works; voice will retry on the next start.';
  }
  if (stage !== 'downloading') return '';
  const done = Number(w?.done ?? 0);
  const total = Number(w?.total ?? 0);
  const rest = eta(Number(w?.eta_s ?? 0));
  const size = total > 0 ? `${bytes(done)} of ${bytes(total)}` : bytes(done);
  return `downloading speech models · ${size}${rest ? ` · ${rest}` : ''}`;
}

/** What the landing's "warming up…" button says while it waits (onboarding
 *  design §6, ON-9): a percent once the download has a known total, the
 *  plain label otherwise — a fast network, a warm cache, or waiting on the
 *  two model loads to finish rather than on any bytes. Clamped to 99%: the
 *  last byte still has to be verified and renamed into place, and a button
 *  that said 100% before `models_ready` flips would read as stuck rather
 *  than as still finishing. */
export function warmupText(w: {
  stage?: string; done?: number; total?: number;
} | undefined | null): string {
  if (w?.stage !== 'downloading') return 'warming up…';
  const total = Number(w?.total ?? 0);
  if (total <= 0) return 'warming up…';
  const done = Number(w?.done ?? 0);
  const pct = Math.max(0, Math.min(99, Math.floor((done / total) * 100)));
  return `warming up… ${pct}% · ${bytes(done)} of ${bytes(total)}`;
}

export function DownloadLine({ className = '' }: { className?: string }) {
  const weights = useSession((s) => s.data.weights);
  const text = downloadText(weights);
  if (!text) return null;
  const failed = weights?.stage === 'error';
  return (
    <span
      role="status"
      className={`font-mono text-body ${className}`}
      style={{ color: failed ? 'var(--error)' : 'var(--fg-faint)' }}
    >
      {text}
    </span>
  );
}
