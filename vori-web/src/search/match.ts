import { MIN_SEARCH_CHARS, type SearchHit } from './types';

/** At most this much context around the first match; the server cuts to the same width. */
export const SNIPPET_CHARS = 160;

/**
 * `foo "bar baz" qux` → `['foo', 'bar baz', 'qux']`, lowercased. An
 * unterminated quote takes the rest as one phrase. Fewer than two characters
 * once trimmed means no terms. Mirrors `vori/search.py` `parse_terms`: the two
 * halves of one search must agree on what was asked.
 */
export function parseTerms(text: string): string[] {
  const t = text.trim();
  if (t.length < MIN_SEARCH_CHARS) return [];
  const out: string[] = [];
  for (const m of t.matchAll(/"([^"]*)"?|(\S+)/g)) {
    const term = (m[1] ?? m[2] ?? '').trim().toLowerCase();
    if (term) out.push(term);
  }
  return out;
}

const flat = (s: string) => s.replace(/\s+/g, ' ').trim();

/** Every term occurs somewhere in the texts joined together (AND, any order). */
export function matchesAll(terms: string[], ...texts: string[]): boolean {
  if (!terms.length) return false;
  const low = texts.join('\n').toLowerCase();
  return terms.every((t) => low.includes(t));
}

function spansIn(low: string, terms: string[], from: number, to: number): [number, number][] {
  const found: [number, number][] = [];
  for (const t of terms) {
    for (let i = low.indexOf(t, from); i >= 0 && i + t.length <= to; i = low.indexOf(t, i + t.length)) {
      found.push([i - from, i + t.length - from]);
    }
  }
  found.sort((a, b) => a[0] - b[0]);
  const merged: [number, number][] = [];
  for (const [s, e] of found) {
    const last = merged[merged.length - 1];
    if (last && s <= last[1]) last[1] = Math.max(last[1], e);
    else merged.push([s, e]);
  }
  return merged;
}

/**
 * ≤ 160 chars of context around the first match in the first text that has
 * one, and `[start, end)` offsets into the returned string. Whitespace is
 * collapsed first so the offsets stay true to what is shown.
 */
export function makeSnippet(texts: string[], terms: string[]): { snippet: string; spans: [number, number][] } {
  for (const raw of texts) {
    const text = flat(raw);
    const low = text.toLowerCase();
    const at = terms.map((t) => low.indexOf(t)).filter((i) => i >= 0);
    if (!at.length) continue;
    if (text.length <= SNIPPET_CHARS) return { snippet: text, spans: spansIn(low, terms, 0, text.length) };
    const first = Math.min(...at);
    let start = Math.max(0, first - Math.floor(SNIPPET_CHARS / 4));
    const end = Math.min(text.length, start + SNIPPET_CHARS);
    start = Math.max(0, end - SNIPPET_CHARS);
    const lead = start > 0 ? '…' : '';
    const tail = end < text.length ? '…' : '';
    const body = text.slice(start + lead.length, end - tail.length);
    const spans = spansIn(low, terms, start + lead.length, end - tail.length)
      .map(([s, e]): [number, number] => [s + lead.length, e + lead.length]);
    return { snippet: lead + body + tail, spans };
  }
  return { snippet: '', spans: [] };
}

/** The runtime shape check: a hit from either side must look the same. */
export function isSearchHit(x: unknown): x is SearchHit {
  const h = x as SearchHit;
  return !!h && typeof h.ref === 'string' && typeof h.title === 'string' && typeof h.snippet === 'string'
    && Array.isArray(h.spans) && h.spans.every((s) => Array.isArray(s) && s.length === 2 && s[0] <= s[1] && s[1] <= h.snippet.length)
    && !!h.jump && typeof h.jump.route === 'string' && typeof h.jump.params === 'object';
}
