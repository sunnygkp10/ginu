/**
 * Display-only tidy-up for a task brief before it goes to MarkdownView.
 * Never written back: the stored brief is untouched.
 *
 * Two things only, and only for text that is plain prose (no code fence, no
 * existing list or heading, nothing the author already structured):
 *  1. inline steps "(1) … (2) …" / "1) … 2) …" become a numbered list, when
 *     at least two markers appear in sequence starting at 1;
 *  2. a single newline becomes a hard break, because markdown folds it away.
 */

const STRUCTURED = /^\s*(```|~~~|#{1,6}\s|[-*+]\s|\d+\.\s|>\s|\|)/m;
// "(n)" or "n)" at the start or after whitespace, followed by whitespace
const MARKER = /(^|\s)\(?(\d{1,2})\)\s+/g;

function normalisePara(text: string): string {
  if (!text || STRUCTURED.test(text)) return text;
  // "1) …" on two or more lines is already a list the author wrote
  if ((text.match(/^\s*\d+\)\s/gm) ?? []).length > 1) return text;

  const found: { n: number; start: number; end: number }[] = [];
  let expect = 1;
  for (const m of text.matchAll(MARKER)) {
    const n = Number(m[2]);
    if (n !== expect) continue;
    const start = (m.index ?? 0) + m[1].length;
    found.push({ n, start, end: (m.index ?? 0) + m[0].length });
    expect++;
  }

  if (found.length < 2) return text.replace(/([^\n])\n(?=[^\n])/g, '$1  \n');

  let out = text.slice(0, found[0].start).trimEnd();
  if (out) out += '\n\n';
  found.forEach((f, i) => {
    const next = found[i + 1];
    const body = text.slice(f.end, next ? next.start : undefined).trim();
    out += `${f.n}. ${body}\n`;
  });
  return out.trimEnd();
}

/** Fences are skipped whole; every other blank-line-separated paragraph is
 *  judged on its own, so one fenced block or list does not stop the rest of
 *  a brief from being tidied. */
export function normaliseBrief(text: string): string {
  if (!text) return text;
  return text.split(/(^(?:```|~~~)[\s\S]*?^(?:```|~~~)[^\n]*$)/m)
    .map((part, i) => (i % 2 ? part : part.split(/\n{2,}/).map(normalisePara).join('\n\n')))
    .join('');
}
