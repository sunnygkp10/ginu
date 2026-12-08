/**
 * A task title cleaned for display. Agents write titles with markdown in them
 * (`**T0.3 — Write `x.py`.** Runs every…`); the board and list show them as
 * plain text. Display only: the stored title is never rewritten, because the
 * janitor and the task-list tick match on it.
 *
 * Strips `**`, `__`, backticks, a leading `#` run and `[text](url)` down to
 * `text`. A full stop left at the very end by a closed bold lead-in is
 * trimmed. A title that is only markup falls back to the input.
 */
export function plainTitle(text: string): string {
  if (!text) return text;
  let s = text.replace(/\[([^\]]*)\]\([^)]*\)/g, '$1');
  const closedBoldStop = /\.(\*\*|__)\s*$/.test(s);
  s = s.replace(/\*\*|__|`/g, '').replace(/^\s*#+\s*/, '');
  s = s.replace(/\s+/g, ' ').trim();
  if (closedBoldStop) s = s.replace(/\.$/, '');
  return s || text;
}
