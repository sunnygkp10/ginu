/**
 * Which inline code in a reply might be a file, and the rule that it only
 * becomes a link once the host has confirmed it (design §6.5). The page never
 * guesses a path out of prose: a candidate is a *question* to the host, and
 * the answer — the subset that are real files inside the workspace — is the
 * only thing that links.
 */

/** `src/parse.ts`, `./a/b.py:42`, `README.md`. A bare word with no extension
 *  and no slash is not a candidate; neither is anything with a space. */
const CANDIDATE = /^((?:\.{0,2}\/)?[\w@.+-]+(?:\/[\w@.+-]+)*)(?::(\d+))?$/;

export interface CodeSpan { code: string; path: string; line: number | null }

export function pathCandidate(code: string): { path: string; line: number | null } | null {
  const m = CANDIDATE.exec(code.trim());
  if (!m) return null;
  const path = m[1];
  const base = path.slice(path.lastIndexOf('/') + 1);
  if (!path.includes('/') && !/\.[A-Za-z][A-Za-z0-9]*$/.test(base)) return null;
  if (/^\.+$/.test(base)) return null;
  return { path, line: m[2] ? Number(m[2]) : null };
}

export type Piece = { text: string } | { code: string };

/** Split reply text into plain runs and `inline code` runs. */
export function splitCode(text: string): Piece[] {
  const out: Piece[] = [];
  const re = /`([^`\n]+)`/g;
  let last = 0;
  for (let m = re.exec(text); m; m = re.exec(text)) {
    if (m.index > last) out.push({ text: text.slice(last, m.index) });
    out.push({ code: m[1] });
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push({ text: text.slice(last) });
  return out;
}

/** Every inline-code run in these texts that is shaped like a path. */
export function candidatePaths(texts: string[]): string[] {
  const seen = new Set<string>();
  for (const t of texts) {
    for (const p of splitCode(t)) {
      if (!('code' in p)) continue;
      const c = pathCandidate(p.code);
      if (c) seen.add(c.path);
    }
  }
  return [...seen];
}
