/**
 * htmlpad 2.8 — the kit's `goto`: states on anchors after cues in and out
 * of order, `miss` for a missing anchor, the scroll and its manual-scroll
 * hold-off, instant and reduced motion. The real kit string, run in this
 * window, driven through the real bridge.
 */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { connectPageFrame, type PageBridge } from './bridge';
import { GOTO_HOLD_MS, GOTO_OFFSET_PX, KIT_JS } from './kitScript';

/** Four sections, the third with two cards; the fourth is "section four". */
const REVIEW = '<article data-page="code-review" data-title="Review">'
  + '<section id="summary" data-label="Summary"><h2>Summary</h2></section>'
  + '<section id="changed" data-label="What changed"><h2>What changed</h2>'
  + '<div id="hunk" data-anchor data-label="The hunk" class="kit-code">x</div></section>'
  + '<section id="risks" data-label="Risks"><h2>Risks</h2>'
  + '<div id="risk-retry" data-anchor data-label="Retry" class="kit-card">r</div>'
  + '<div id="risk-cache" data-anchor data-label="Cache" class="kit-card">c</div></section>'
  + '<section id="verdict" data-label="Verdict"><h2>Verdict</h2></section></article>';

/** An explainer with its own steps: anchors inherit their nearest step. */
const STEPPED = '<article data-page="explainer" data-title="E">'
  + '<section id="one" data-label="One" data-step="1"><h2>One</h2>'
  + '<div id="one-a" data-anchor data-label="A">a</div>'
  + '<div id="one-b" data-anchor data-label="B" data-step="2">b</div></section>'
  + '<section id="two" data-label="Two" data-step="3"><h2>Two</h2></section></article>';

const frameWindow = {
  postMessage(data: unknown, _origin: string, transfer?: Transferable[]) {
    window.dispatchEvent(new MessageEvent('message', {
      data, source: window.parent, ports: (transfer ?? []) as MessagePort[],
    }));
  },
} as unknown as Window;

let misses: string[] = [];
let errors: string[] = [];
let points: Array<[string, string]> = [];

async function mountKit(html: string): Promise<PageBridge> {
  document.body.innerHTML = html;
  // eslint-disable-next-line no-new-func
  new Function(KIT_JS)();
  const b = connectPageFrame(frameWindow, {
    onMiss: (id) => misses.push(id),
    onPoint: (id, how) => points.push([id, how]),
    onError: (m) => errors.push(m),
  });
  await vi.waitFor(() => expect(b.ready).toBe(true));
  return b;
}

const tick = () => new Promise((r) => setTimeout(r, 0));
async function cue(b: PageBridge, id: string, instant?: boolean) {
  b.post(instant === undefined ? { t: 'cue', id } : { t: 'cue', id, instant });
  await tick(); await tick();
}

function states(): Record<string, string | null> {
  const out: Record<string, string | null> = {};
  document.querySelectorAll('article > section[id], [data-anchor][id]').forEach((el) => {
    out[el.id] = el.getAttribute('data-state');
  });
  return out;
}
const stepNow = () => document.querySelector('article')!.getAttribute('data-step-now');

let bridges: PageBridge[] = [];
beforeEach(() => {
  misses = [];
  errors = [];
  points = [];
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {});
});
afterEach(() => {
  bridges.forEach((b) => b.close());
  bridges = [];
  document.body.innerHTML = '';
  vi.restoreAllMocks();
});

async function kit(html = REVIEW) {
  const b = await mountKit(html);
  bridges.push(b);
  return b;
}

describe('states after cues', () => {
  test('in order: earlier steps done, later todo, the cued anchor current', async () => {
    const b = await kit();
    await cue(b, 'summary');
    expect(states()).toEqual({ summary: 'current', changed: 'todo', hunk: 'todo', risks: 'todo',
      'risk-retry': 'todo', 'risk-cache': 'todo', verdict: 'todo' });
    expect(stepNow()).toBe('1');
    await cue(b, 'hunk');
    expect(states()).toEqual({ summary: 'done', changed: null, hunk: 'current', risks: 'todo',
      'risk-retry': 'todo', 'risk-cache': 'todo', verdict: 'todo' });
    expect(stepNow()).toBe('2');
    await cue(b, 'risk-cache');
    expect(states()).toEqual({ summary: 'done', changed: 'done', hunk: 'done', risks: null,
      'risk-retry': null, 'risk-cache': 'current', verdict: 'todo' });
    expect(stepNow()).toBe('3');
  });

  test('out of order: going back re-derives every state, and a repeat changes nothing', async () => {
    const b = await kit();
    await cue(b, 'verdict');
    await cue(b, 'summary');
    expect(states()).toEqual({ summary: 'current', changed: 'todo', hunk: 'todo', risks: 'todo',
      'risk-retry': 'todo', 'risk-cache': 'todo', verdict: 'todo' });
    const before = document.body.innerHTML;
    await cue(b, 'summary');
    expect(document.body.innerHTML).toBe(before);
    await cue(b, 'risk-retry');
    await cue(b, 'changed');
    expect(states()).toEqual({ summary: 'done', changed: 'current', hunk: null, risks: 'todo',
      'risk-retry': 'todo', 'risk-cache': 'todo', verdict: 'todo' });
  });

  test("an explainer's own steps, inherited by anchors without one", async () => {
    const b = await kit(STEPPED);
    await cue(b, 'one-b');
    expect(states()).toEqual({ one: 'done', 'one-a': 'done', 'one-b': 'current', two: 'todo' });
    expect(stepNow()).toBe('2');
  });

  test('a cue for a missing anchor posts miss and changes nothing', async () => {
    const b = await kit();
    await cue(b, 'hunk');
    const before = document.body.innerHTML;
    await cue(b, 'nowhere');
    expect(misses).toEqual(['nowhere']);
    expect(document.body.innerHTML).toBe(before);
    // an element that exists but is not an anchor is a miss too
    document.querySelector('h2')!.id = 'heading';
    await cue(b, 'heading');
    expect(misses).toEqual(['nowhere', 'heading']);
    expect(errors).toEqual([]);
  });
});

describe('the scroll', () => {
  const lastScroll = () => {
    const calls = (window.scrollTo as unknown as ReturnType<typeof vi.fn>).mock.calls;
    return calls.at(-1)?.[0] as ScrollToOptions | undefined;
  };

  test('smooth, with the anchor a fixed offset below the top edge', async () => {
    const b = await kit();
    const el = document.getElementById('verdict')!;
    vi.spyOn(el, 'getBoundingClientRect').mockReturnValue({ top: 900 } as DOMRect);
    await cue(b, 'verdict');
    expect(lastScroll()).toEqual({ top: 900 - GOTO_OFFSET_PX, behavior: 'smooth' });
  });

  test('instant when the cue says so, and when reduced motion is preferred', async () => {
    const b = await kit();
    await cue(b, 'risks', true);
    expect(lastScroll()?.behavior).toBe('auto');
    vi.spyOn(window, 'matchMedia').mockImplementation((q: string) => ({
      matches: q.includes('reduce'), media: q,
    }) as MediaQueryList);
    await cue(b, 'verdict');
    expect(lastScroll()?.behavior).toBe('auto');
  });

  test('a hand scroll in the last three seconds holds the scroll, not the highlight', async () => {
    const b = await kit();
    let now = 1_000_000;
    vi.spyOn(Date, 'now').mockImplementation(() => now);
    window.dispatchEvent(new Event('wheel'));
    const n = (window.scrollTo as unknown as ReturnType<typeof vi.fn>).mock.calls.length;
    now += GOTO_HOLD_MS - 1;
    await cue(b, 'risks');
    expect(states().risks).toBe('current');
    expect((window.scrollTo as unknown as ReturnType<typeof vi.fn>).mock.calls.length).toBe(n);
    now += 2;
    await cue(b, 'verdict');
    expect((window.scrollTo as unknown as ReturnType<typeof vi.fn>).mock.calls.length).toBe(n + 1);
  });

  test('a touch scroll and the paging keys count as a hand scroll; typing does not', async () => {
    const b = await kit();
    let now = 5_000_000;
    vi.spyOn(Date, 'now').mockImplementation(() => now);
    const count = () => (window.scrollTo as unknown as ReturnType<typeof vi.fn>).mock.calls.length;
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'a' }));
    await cue(b, 'summary');
    expect(count()).toBe(1);
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'PageDown' }));
    await cue(b, 'risks');
    expect(count()).toBe(1);
    now += GOTO_HOLD_MS + 1;
    window.dispatchEvent(new Event('touchmove'));
    await cue(b, 'verdict');
    expect(count()).toBe(1);
  });
});

describe('the reporter (2.12)', () => {
  test('an untrusted synthetic click or selection reports nothing', async () => {
    const b = await kit();
    const card = document.getElementById('risk-retry')!;
    card.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, clientX: 5, clientY: 5 }));
    card.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, clientX: 5, clientY: 5 }));
    card.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    const range = document.createRange();
    range.selectNodeContents(card);
    window.getSelection()!.removeAllRanges();
    window.getSelection()!.addRange(range);
    document.dispatchEvent(new Event('selectionchange'));
    await new Promise((r) => setTimeout(r, 450));
    expect(points).toEqual([]);
    expect(card.hasAttribute('data-pointed')).toBe(false);
    b.close();
  });

  test('point-clear leaves an outline the kit did not draw itself', async () => {
    const b = await kit();
    const card = document.getElementById('risk-cache')!;
    card.setAttribute('data-pointed', '');
    // the kit only clears what it pointed itself; a stray attribute stays
    b.post({ t: 'point-clear' });
    await tick(); await tick();
    expect(card.hasAttribute('data-pointed')).toBe(true);
    expect(errors).toEqual([]);
  });
});
