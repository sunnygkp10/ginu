/**
 * The highlight engine behind panel find (search design §4.1). It reads the
 * DOM a panel already rendered and never writes to it: matches are `Range`s,
 * painted through the CSS Custom Highlight API, so React-owned nodes and the
 * streaming transcript are left alone. Where `CSS.highlights` is missing the
 * current match still counts and steps; it is marked with a data attribute
 * the stylesheet outlines.
 *
 * Pure of any panel: give it an element and a string.
 */

export const HIGHLIGHT_ALL = 'find';
export const HIGHLIGHT_CURRENT = 'find-current';
/** Set on the element holding the current match when the Highlight API is absent. */
export const FALLBACK_ATTR = 'data-find-current';
/** Put on anything inside a panel that must not be searched (the find bar itself). */
export const SKIP_ATTR = 'data-find-skip';

/** Below this the field is noise: one letter matches half the page. */
export const MIN_QUERY = 2;

const SKIP_TAGS = new Set(['SCRIPT', 'STYLE', 'TEXTAREA', 'INPUT', 'SELECT', 'NOSCRIPT']);
const INLINE_TAGS = new Set([
  'A', 'B', 'I', 'EM', 'STRONG', 'SPAN', 'CODE', 'MARK', 'SMALL', 'SUB', 'SUP', 'KBD', 'U', 'S',
  'DEL', 'INS', 'ABBR', 'CITE', 'Q', 'TIME', 'VAR', 'SAMP', 'BDI', 'BDO', 'WBR',
]);

export interface CollectOptions {
  /** Extra nodes to leave out, beyond script/style/form fields and `data-find-skip`. */
  skip?: (el: Element) => boolean;
}

/** Case-fold one code unit at a time so offsets in the folded text are offsets in the original. */
function fold(s: string): string {
  let out = '';
  for (const ch of s) {
    const l = ch.toLowerCase();
    out += l.length === ch.length ? l : ch;
  }
  return out;
}

function isInline(el: Element, cache: Map<Element, boolean>): boolean {
  const hit = cache.get(el);
  if (hit !== undefined) return hit;
  let inline = INLINE_TAGS.has(el.tagName);
  try {
    const d = getComputedStyle(el).display;
    if (d) inline = d.startsWith('inline') || d === 'contents';
  } catch { /* no layout engine: the tag guess stands */ }
  cache.set(el, inline);
  return inline;
}

/** The element that gives this text node its line: the first non-inline ancestor. */
function blockOf(node: Node, root: Element, cache: Map<Element, boolean>): Element {
  let el = node.parentElement;
  while (el && el !== root && isInline(el, cache)) el = el.parentElement;
  return el ?? root;
}

function isSkipped(node: Node, root: Element, opts: CollectOptions): boolean {
  for (let el = node.parentElement; el; el = el.parentElement) {
    if (SKIP_TAGS.has(el.tagName) || el.hasAttribute(SKIP_ATTR) || opts.skip?.(el)) return true;
    if (el === root) break;
  }
  return false;
}

/**
 * Every case-insensitive literal occurrence of `query` under `root`, in
 * document order. A match may cross inline elements (`fo<b>o</b>`) but never a
 * block boundary, so two adjacent lines cannot make a match between them.
 */
export function collectRanges(root: Element, query: string, opts: CollectOptions = {}): Range[] {
  const needle = fold(query);
  if (needle.length < MIN_QUERY) return [];
  const doc = root.ownerDocument;
  const walker = doc.createTreeWalker(root, 4 /* NodeFilter.SHOW_TEXT */);
  const cache = new Map<Element, boolean>();

  const out: Range[] = [];
  let run: { node: Text; start: number }[] = [];
  let text = '';
  let runBlock: Element | null = null;

  const flush = () => {
    if (!run.length) return;
    const hay = fold(text);
    for (let at = hay.indexOf(needle); at !== -1; at = hay.indexOf(needle, at + needle.length)) {
      const end = at + needle.length;
      const first = locate(run, at, false);
      const last = locate(run, end, true);
      if (!first || !last) continue;
      const range = doc.createRange();
      range.setStart(first.node, first.offset);
      range.setEnd(last.node, last.offset);
      out.push(range);
    }
    run = [];
    text = '';
  };

  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const node = n as Text;
    if (!node.data || isSkipped(node, root, opts)) continue;
    const block = blockOf(node, root, cache);
    if (block !== runBlock) { flush(); runBlock = block; }
    run.push({ node, start: text.length });
    text += node.data;
  }
  flush();
  return out;
}

/** Map an offset in a run's joined text back to a node and an offset inside it. */
function locate(run: { node: Text; start: number }[], at: number, isEnd: boolean): { node: Text; offset: number } | null {
  for (let i = 0; i < run.length; i++) {
    const { node, start } = run[i];
    const end = start + node.data.length;
    // a range's start belongs to the node it begins in; its end to the node it ends in
    if (isEnd ? at > start && at <= end : at >= start && at < end) return { node, offset: at - start };
  }
  return null;
}

function highlightApi(): { map: Map<string, unknown>; Highlight: new (...r: Range[]) => unknown } | null {
  const g = globalThis as unknown as { CSS?: { highlights?: Map<string, unknown> }; Highlight?: new (...r: Range[]) => unknown };
  if (!g.CSS?.highlights || !g.Highlight) return null;
  return { map: g.CSS.highlights, Highlight: g.Highlight };
}

export function hasHighlightApi(): boolean {
  return highlightApi() !== null;
}

function currentMarked(): Element[] {
  return Array.from(document.querySelectorAll(`[${FALLBACK_ATTR}]`));
}

/** Paint all matches and the current one; `current` of -1 paints no current. */
export function paint(ranges: Range[], current: number): void {
  clearPaint();
  if (!ranges.length) return;
  const api = highlightApi();
  if (api) {
    api.map.set(HIGHLIGHT_ALL, new api.Highlight(...ranges));
    if (current >= 0 && ranges[current]) api.map.set(HIGHLIGHT_CURRENT, new api.Highlight(ranges[current]));
    return;
  }
  const el = current >= 0 ? ranges[current]?.startContainer.parentElement : null;
  el?.setAttribute(FALLBACK_ATTR, '');
}

export function clearPaint(): void {
  const api = highlightApi();
  if (api) {
    api.map.delete(HIGHLIGHT_ALL);
    api.map.delete(HIGHLIGHT_CURRENT);
  }
  for (const el of currentMarked()) el.removeAttribute(FALLBACK_ATTR);
}

/** Next index with wrap; `-1` when there is nothing to step to. */
export function step(index: number, count: number, dir: 1 | -1): number {
  if (count <= 0) return -1;
  if (index < 0) return dir === 1 ? 0 : count - 1;
  return (index + dir + count) % count;
}

/**
 * After a re-collect: the index of the range that starts where `prev` did, or
 * the same ordinal clamped into the new list. Text that streamed in after the
 * match leaves the current one where it was.
 */
export function carryCurrent(prev: Range | null, prevIndex: number, next: Range[]): number {
  if (!next.length) return -1;
  if (prev) {
    const same = next.findIndex((r) => r.startContainer === prev.startContainer && r.startOffset === prev.startOffset);
    if (same >= 0) return same;
  }
  return Math.min(Math.max(prevIndex, 0), next.length - 1);
}

/** Bring a match to the middle of its scroller. Absent in layout-less environments. */
export function reveal(range: Range): void {
  const el = range.startContainer.parentElement as (Element & { scrollIntoView?: (o: ScrollIntoViewOptions) => void }) | null;
  el?.scrollIntoView?.({ block: 'center', inline: 'nearest' });
}
