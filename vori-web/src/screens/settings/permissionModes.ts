/** Ginu's four permission modes as the app names them (permission modes
 *  §1.2). The backend's slice is the authority for labels; this is the
 *  fallback for an older server, and the one place an old CLI spelling a
 *  pre-modes backend still reports is read as a Ginu mode (§9.1). */
export const MODE_LABELS: Record<string, string> = {
  full_auto: 'Full auto', edit: 'Edit automatically', ask: 'Ask', read_only: 'Read only',
};

const ALIASES: Record<string, string> = {
  bypassPermissions: 'full_auto', auto: 'full_auto', dontAsk: 'full_auto',
  acceptEdits: 'edit', plan: 'read_only', default: 'ask', vori: 'ask', manual: 'ask',
};

/** A Ginu mode id from either spelling, or null for anything else. */
export function modeId(raw: string | null | undefined): string | null {
  if (!raw) return null;
  if (raw in MODE_LABELS) return raw;
  return ALIASES[raw] ?? null;
}
