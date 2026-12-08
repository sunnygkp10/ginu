/**
 * Slide mode: an explainer shows the one section Ginu is on. The real kit
 * string, driven through the real bridge, like kit.test.ts.
 */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { connectPageFrame, type PageBridge } from './bridge';
import { KIT_JS } from './kitScript';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const KIT_CSS = readFileSync(join(__dirname, 'kit.css'), 'utf8');

const EXPLAINER = (attrs = '') => `<article data-page="explainer" data-title="E"${attrs}>`
  + '<h1>Title</h1>'
  + '<section id="one" data-label="One"><h2>One</h2><div id="one-a" data-anchor data-label="A">a</div></section>'
  + '<section id="two" data-label="Two"><h2>Two</h2></section>'
  + '<section id="three" data-label="Three"><h2>Three</h2></section></article>';

const frameWindow = {
  postMessage(data: unknown, _o: string, transfer?: Transferable[]) {
    window.dispatchEvent(new MessageEvent('message', {
      data, source: window.parent, ports: (transfer ?? []) as MessagePort[],
    }));
  },
} as unknown as Window;

let views: string[] = [];
let bridge: PageBridge | null = null;
const tick = () => new Promise((r) => setTimeout(r, 0));
const art = () => document.querySelector('article')!;
const active = () => [...document.querySelectorAll('article > section')]
  .filter((s) => s.hasAttribute('data-active')).map((s) => s.id);
const nav = (name: string) => [...document.querySelectorAll('.kit-nav button')]
  .find((b) => b.getAttribute('aria-label') === name) as HTMLButtonElement;

async function mount(html: string) {
  document.body.innerHTML = html;
  // eslint-disable-next-line no-new-func
  new Function(KIT_JS)();
  bridge = connectPageFrame(frameWindow, { onView: (id) => views.push(id) });
  await vi.waitFor(() => expect(bridge!.ready).toBe(true));
}

beforeEach(() => {
  views = [];
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {});
});
afterEach(() => {
  bridge?.close();
  bridge = null;
  document.body.innerHTML = '';
  document.body.removeAttribute('data-kit-slides');
  vi.restoreAllMocks();
});

describe('slide mode', () => {
  test('an explainer starts on step one alone, with the nav', async () => {
    await mount(EXPLAINER());
    expect(art().getAttribute('data-slides')).toBe('3');
    expect(art().getAttribute('data-slide')).toBe('1');
    expect(active()).toEqual(['one']);
    expect(document.querySelector('.kit-nav-count')!.textContent).toBe('1 / 3');
    expect(nav('Previous step').disabled).toBe(true);
    expect(document.querySelector('h2')!.getAttribute('data-n')).toBe('01');
  });

  test('a cue turns the slide, an anchor inside a section shows its section', async () => {
    await mount(EXPLAINER());
    bridge!.post({ t: 'cue', id: 'three' });
    await tick(); await tick();
    expect(active()).toEqual(['three']);
    expect(art().getAttribute('data-slide')).toBe('3');
    expect(nav('Next step').disabled).toBe(true);
    bridge!.post({ t: 'cue', id: 'one-a' });
    await tick(); await tick();
    expect(active()).toEqual(['one']);
  });

  test('next and previous step it, and report where the user is', async () => {
    await mount(EXPLAINER());
    nav('Next step').click();
    await tick(); await tick();
    expect(active()).toEqual(['two']);
    expect(document.getElementById('two')!.getAttribute('data-state')).toBe('current');
    expect(views).toContain('two');
    nav('Previous step').click();
    await tick();
    expect(active()).toEqual(['one']);
    nav('Previous step').click();           // at the start: nothing
    expect(active()).toEqual(['one']);
  });

  test('a step message from the host turns the slide, and nothing else does', async () => {
    await mount(EXPLAINER());
    bridge!.post({ t: 'step', d: 1 });
    await vi.waitFor(() => expect(active()).toEqual(['two']));
    bridge!.post({ t: 'step', d: -1 });
    await vi.waitFor(() => expect(active()).toEqual(['one']));
    expect(bridge!.post({ t: 'step', d: 2 } as never)).toBe(false);
  });

  test('a horizontal swipe steps, a vertical one does not', async () => {
    await mount(EXPLAINER());
    const swipe = (dx: number, dy: number) => {
      const t = (x: number, y: number) => ({ clientX: x, clientY: y }) as Touch;
      const start = new Event('touchstart') as Event & { touches: Touch[] };
      start.touches = [t(200, 200)];
      document.dispatchEvent(start);
      const end = new Event('touchend') as Event & { changedTouches: Touch[] };
      end.changedTouches = [t(200 + dx, 200 + dy)];
      document.dispatchEvent(end);
    };
    swipe(-10, 0); expect(active()).toEqual(['one']);
    swipe(-120, 10); expect(active()).toEqual(['two']);
    swipe(0, -150); expect(active()).toEqual(['two']);
    swipe(120, 0); expect(active()).toEqual(['one']);
  });

  test('the leaving section is kept for one exit, and not at all under reduced motion', async () => {
    await mount(EXPLAINER());
    nav('Next step').click();
    expect(document.getElementById('one')!.hasAttribute('data-leaving')).toBe(true);
    nav('Next step').click();
    expect(document.getElementById('one')!.hasAttribute('data-leaving')).toBe(false);
    window.matchMedia = ((q: string) => ({ matches: /reduce/.test(q), media: q })) as typeof window.matchMedia;
    nav('Previous step').click();
    expect(document.getElementById('three')!.hasAttribute('data-leaving')).toBe(false);
    expect(active()).toEqual(['two']);
  });

  test('data-layout="scroll" and other page kinds keep the scrolling layout', async () => {
    await mount(EXPLAINER(' data-layout="scroll"'));
    expect(art().hasAttribute('data-slides')).toBe(false);
    expect(document.querySelector('.kit-nav')).toBeNull();
    bridge!.close();
    document.body.innerHTML = EXPLAINER().replace('"explainer"', '"code-review"');
    // eslint-disable-next-line no-new-func
    new Function(KIT_JS)();
    expect(art().hasAttribute('data-slides')).toBe(false);
  });
});

describe('slide css', () => {
  test('hides inactive sections, enters and exits on motion tokens, exit faster', () => {
    expect(KIT_CSS).toMatch(/article\[data-slides\] > section:not\(\[data-active\]\):not\(\[data-leaving\]\) \{ display: none; \}/);
    expect(KIT_CSS).toMatch(/kit-slide-in var\(--dur-enter\)/);
    expect(KIT_CSS).toMatch(/kit-slide-out var\(--dur-exit\)/);
    // the animation only exists where motion is allowed
    const at = KIT_CSS.indexOf('@keyframes kit-slide-in');
    expect(KIT_CSS.lastIndexOf('prefers-reduced-motion: no-preference', at)).toBeGreaterThan(KIT_CSS.indexOf('SLIDE MODE'));
  });
});
