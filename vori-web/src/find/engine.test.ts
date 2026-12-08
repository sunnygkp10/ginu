import { afterEach, describe, expect, it } from 'vitest';
import { carryCurrent, clearPaint, collectRanges, FALLBACK_ATTR, hasHighlightApi, HIGHLIGHT_ALL, HIGHLIGHT_CURRENT, paint, step } from './engine';

function mount(html: string): HTMLElement {
  const el = document.createElement('div');
  el.innerHTML = html;
  document.body.appendChild(el);
  return el;
}
const texts = (rs: Range[]) => rs.map((r) => r.toString());

afterEach(() => {
  document.body.innerHTML = '';
  delete (globalThis as { CSS?: unknown }).CSS;
  delete (globalThis as { Highlight?: unknown }).Highlight;
});

describe('collectRanges', () => {
  it('finds every match, ignoring case', () => {
    const el = mount('<p>Alpha beta ALPHA</p><p>alpha</p>');
    expect(texts(collectRanges(el, 'alpha'))).toEqual(['Alpha', 'ALPHA', 'alpha']);
  });

  it('matches across nested inline elements', () => {
    const el = mount('<p>say fo<b>o</b> and <em>b<code>a</code>r</em></p>');
    expect(texts(collectRanges(el, 'foo'))).toEqual(['foo']);
    expect(texts(collectRanges(el, 'bar'))).toEqual(['bar']);
  });

  it('never matches across a block boundary', () => {
    const el = mount('<div>abc</div><div>def</div>');
    expect(collectRanges(el, 'cd')).toEqual([]);
  });

  it('skips the find bar and form fields', () => {
    const el = mount('<p>needle</p><div data-find-skip>needle</div><textarea>needle</textarea>');
    expect(collectRanges(el, 'needle')).toHaveLength(1);
  });

  it('returns nothing for an empty or one-character query', () => {
    const el = mount('<p>aaa</p>');
    expect(collectRanges(el, '')).toEqual([]);
    expect(collectRanges(el, 'a')).toEqual([]);
  });

  it('does not mutate the observed DOM', () => {
    const el = mount('<p>one <b>two</b> one</p>');
    const before = el.innerHTML;
    const rs = collectRanges(el, 'one');
    paint(rs, 0);
    expect(el.innerHTML.replace(` ${FALLBACK_ATTR}=""`, '')).toBe(before);
    clearPaint();
    expect(el.innerHTML).toBe(before);
  });
});

describe('step', () => {
  it('wraps at both ends', () => {
    expect(step(2, 3, 1)).toBe(0);
    expect(step(0, 3, -1)).toBe(2);
    expect(step(-1, 3, 1)).toBe(0);
    expect(step(-1, 3, -1)).toBe(2);
    expect(step(-1, 0, 1)).toBe(-1);
  });
});

describe('carryCurrent', () => {
  it('keeps the match that starts where the old one did, and falls back to the ordinal', () => {
    const el = mount('<p>x one</p><p>one</p>');
    const first = collectRanges(el, 'one');
    expect(carryCurrent(first[1], 1, collectRanges(el, 'one'))).toBe(1);
    // a line streams in above: the same text node still holds the match
    el.insertBefore(Object.assign(document.createElement('p'), { textContent: 'one more' }), el.firstChild);
    const after = collectRanges(el, 'one');
    expect(after).toHaveLength(3);
    expect(carryCurrent(first[1], 1, after)).toBe(2);
    // the node is gone: ordinal, clamped
    el.innerHTML = '<p>one</p>';
    expect(carryCurrent(first[1], 1, collectRanges(el, 'one'))).toBe(0);
    expect(carryCurrent(null, 0, [])).toBe(-1);
  });
});

describe('paint', () => {
  it('uses the Highlight API when present', () => {
    class FakeHighlight { ranges: Range[]; constructor(...r: Range[]) { this.ranges = r; } }
    const map = new Map<string, FakeHighlight>();
    Object.assign(globalThis, { CSS: { highlights: map }, Highlight: FakeHighlight });
    expect(hasHighlightApi()).toBe(true);
    const el = mount('<p>aa bb aa</p>');
    const rs = collectRanges(el, 'aa');
    paint(rs, 1);
    expect(map.get(HIGHLIGHT_ALL)?.ranges).toHaveLength(2);
    expect(map.get(HIGHLIGHT_CURRENT)?.ranges).toEqual([rs[1]]);
    clearPaint();
    expect(map.size).toBe(0);
  });

  it('marks the current match\'s element when the API is missing', () => {
    expect(hasHighlightApi()).toBe(false);
    const el = mount('<p id="a">aa</p><p id="b">aa</p>');
    const rs = collectRanges(el, 'aa');
    paint(rs, 1);
    expect(el.querySelector('#b')).toHaveAttribute(FALLBACK_ATTR);
    expect(el.querySelector('#a')).not.toHaveAttribute(FALLBACK_ATTR);
    paint(rs, 0);
    expect(el.querySelectorAll(`[${FALLBACK_ATTR}]`)).toHaveLength(1);
    clearPaint();
    expect(el.querySelectorAll(`[${FALLBACK_ATTR}]`)).toHaveLength(0);
  });
});
