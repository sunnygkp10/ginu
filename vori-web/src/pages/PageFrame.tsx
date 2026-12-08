/**
 * The page frame (htmlpad design §5.1–5.4, tasks 1.6 and 2.7): a stored
 * scratchpad page, fetched by id and mounted in a sandboxed `srcdoc`
 * iframe, running the page kit and nothing else.
 *
 * The one script that runs is the kit (`kitScript.ts`), and three things keep
 * it the only one, all pinned by `PageFrame.test.tsx`:
 *
 *   1. **`sandbox="allow-scripts"`** and not one token more: never
 *      `allow-same-origin` (an opaque origin: no host DOM, cookies, storage
 *      or Ginu state), never popups, forms, modals, downloads or navigation
 *      of the app. Not `SurfaceFrame`'s string: a surface may open a link
 *      in a new tab; once script runs, a popup is a way to carry data out.
 *   2. **The in-document CSP**, first thing in `<head>`: `script-src` is a
 *      nonce minted per mount that only the host-written kit `<script>`
 *      carries, so author markup cannot run script even if a `<script>` or
 *      an `on*` attribute got past the validator — inline handlers cannot
 *      be nonced. `default-src 'none'` closes fetch, frames, workers and
 *      media; images and fonts only as `data:`; `base-uri` and
 *      `form-action` shut. CSS reaches the network with no JavaScript at
 *      all, the reason at the top of `SurfaceFrame.tsx`.
 *   3. **The bridge** (`bridge.ts`): one `MessageChannel`, handed over on
 *      `load`; nothing listens on `window`, and every message from the
 *      frame is validated before it is read.
 *
 * The validator (`vori/pages/check.py`) refuses all of this at save time
 * too; the frame does not trust that it ran.
 * Tokens are injected because custom properties do not cross a document
 * boundary. A page styles ONLY from the document tokens (`--doc-*`
 * colours, `--font-*` faces), plus the six type roles,
 * the motion tokens and the space steps — so those, and only those, are
 * resolved off this component's own host element (inside `.pad-doc`, so
 * the scratchpad's theme, light scope and zoom all reach the frame) and
 * written into the document ahead of the kit stylesheet and the page.
 *
 * Failure always ends at the plain form the component carries: a fetch
 * that fails, one that takes longer than `FETCH_DEADLINE_MS` (it is still
 * shown if it lands later), and a frame that does not load in time.
 */

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import type { Component } from 'vori-types';
import tokens from '../../design-tokens.json';
import { roleSize } from '../extensions/surfaces/SurfaceFrame';
import { usePadScope } from '../scratchpad/padEngage';
import { useView } from '../store/view';
import { connectPageFrame, pointLimiter, type PageBridge } from './bridge';
import { useAgents } from '../store/slices';
import { useViewFacet } from '../app/viewReport';
import type { PagePosition } from 'vori-types';
import { connection } from '../connection/connection';
import { cueRunner, wireCueRunner } from './cueRunner';
import { KIT_CSS } from './kitCss';
import { KIT_JS } from './kitScript';
import { fetchPage } from './pageSource';

/** The sandbox attribute, exactly: script, and nothing else. */
export const SANDBOX = 'allow-scripts';

/** The in-document policy (design §5.2): the kit's nonce is the only way
 *  a script runs. */
export function cspFor(nonce: string): string {
  return `default-src 'none'; script-src 'nonce-${nonce}'; style-src 'unsafe-inline'; `
    + "img-src data:; font-src data:; base-uri 'none'; form-action 'none'";
}

/**
 * Elements that can navigate the frame, load another document into it or
 * submit out of it — the things CSP cannot stop once the frame is live.
 * Measured (WebKit and Chromium, the hostile fixture): a
 * `<meta http-equiv="refresh">` in the body navigates the frame through
 * the nonce policy, and the kit dies with the document. The validator
 * refuses all of these at save time (`forbidden-element`); the frame does
 * not trust that it ran, so a fragment carrying any of them is never
 * mounted and the plain form is shown instead. `<script>` is not here: the
 * nonce policy stops it (same measurement), and the validator refuses it.
 */
export const NAVIGATING = [
  'meta', 'base', 'a', 'area', 'form', 'iframe', 'frame', 'frameset', 'object', 'embed',
  'applet', 'portal', 'link',
];

/** The navigating elements a fragment holds, found by an inert parse: a
 *  `DOMParser` document runs no script and loads nothing. */
export function navigatingElements(fragment: string): string[] {
  let doc: Document;
  try {
    doc = new DOMParser().parseFromString(`<!doctype html><body>${fragment}`, 'text/html');
  } catch {
    return ['unparseable'];
  }
  const found = new Set<string>();
  for (const el of Array.from(doc.querySelectorAll(NAVIGATING.join(',')))) {
    found.add(el.localName);
  }
  // a parse moves <meta>/<base>/<link> before <body> into the head
  for (const el of Array.from(doc.head.children)) found.add(el.localName);
  return [...found].sort();
}

/** A fresh nonce: 128 random bits, base64. One per mount. */
export function mintNonce(): string {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return btoa(String.fromCharCode(...bytes));
}

/** How long the HTML gets to arrive before the plain form is shown (design
 *  §7.3). The fetch is not abandoned: a late page still replaces it. */
export const FETCH_DEADLINE_MS = 5000;

/** How long a fetched page gets to fire `load` (the `SurfaceFrame` deadline). */
export const LOAD_DEADLINE_MS = 3000;

/** The kit beats once a second; three missed and the frame is dead
 *  (design §7.3): removed, the plain form shown, `page_frame_dead` logged. */
/** How long the anchor nearest the top must hold before it is reported as
 *  where the user is looking (htmlpad §8.6). */
export const VIEW_SETTLE_MS = 500;
export const BEAT_DEADLINE_MS = 3000;
const WATCH_EVERY_MS = 250;

/** A loaded frame whose kit has not said ready by now is logged once as
 *  `page_kit_silent`: the heartbeat watchdog only arms after `ready`, so
 *  without this a kit the policy refused leaves the page rendering and
 *  nothing else working, with no trace anywhere. */
export const KIT_SILENT_MS = 4000;

const DOC_VARS: string[] = [...tokens.docColors, ...tokens.fonts];
const RADIUS_VARS: string[] = Object.values(tokens.radii)
  .map((v) => /^var\((--[\w-]+)\)$/.exec(String(v))?.[1] ?? '')
  .filter(Boolean);
const OTHER_VARS: string[] = [...tokens.durations, ...tokens.easings, ...tokens.spacing, ...RADIUS_VARS];
const ROLES: string[] = Object.keys(tokens.typeRoles);

/** The trusted preamble: this host's resolved value for every token a page
 *  may name, then the kit's base stylesheet. */
export function tokensCss(host: Element | null): string {
  const decls: string[] = [];
  if (host) {
    const css = getComputedStyle(host);
    for (const name of [...DOC_VARS, ...OTHER_VARS]) {
      const value = css.getPropertyValue(name).trim();
      if (value) decls.push(`${name}: ${value};`);
    }
    for (const role of ROLES) decls.push(`--fs-${role}: ${roleSize(host, role)};`);
  }
  return `:root {\n${decls.map((d) => `  ${d}`).join('\n')}\n}`;
}

export function pagePreamble(host: Element | null): string {
  return [tokensCss(host), KIT_CSS].join('\n');
}

/** The whole document: policy first, then the kit script, the trusted
 *  preamble and kit stylesheet, then the page fragment exactly as stored. */
export function pageDocFor(fragment: string, host: Element | null, nonce: string): string {
  return [
    '<!doctype html>',
    '<html><head>',
    `<meta http-equiv="Content-Security-Policy" content="${cspFor(nonce)}">`,
    `<script nonce="${nonce}">${KIT_JS}</script>`,
    '<meta charset="utf-8">',
    '<meta name="viewport" content="width=device-width, initial-scale=1">',
    // two stylesheets: the tokens alone have an id, so a theme change can
    // replace them in the live frame (the kit's `theme` message)
    `<style id="vori-tokens">\n${tokensCss(host)}\n</style>`,
    `<style>\n${KIT_CSS}\n</style>`,
    '</head><body>',
    fragment,
    '</body></html>',
  ].join('\n');
}

type Fetch = { state: 'pending' | 'failed' } | { state: 'ok'; html: string };

const ARROW_WIDGETS = 'input,textarea,select,[contenteditable],[role=slider],[role=separator],[role=tab],[role=tablist],[role=listbox],[role=menu],[role=menuitem],[role=option],[role=radio],[role=radiogroup],[role=spinbutton],[role=tree],[role=grid]';

/** Is something else using the arrow keys right now: focus in an editable
 *  element or an arrow-driven widget, or an overlay that owns them. */
export function arrowsOwned(target: EventTarget | null): boolean {
  if (document.querySelector('[data-owns-arrows]')) return true;
  const t = target instanceof Element ? target : null;
  if (!t) return false;
  if ((t as HTMLElement).isContentEditable) return true;
  return !!t.closest(ARROW_WIDGETS);
}

export function PageFrame({ obj, fallback }: {
  obj: Component;
  /** the plain form of the same page, shown until (and unless) it lands */
  fallback: ReactNode;
}) {
  const theme = useView((s) => s.resolvedTheme);
  const scope = usePadScope();
  const host = useRef<HTMLDivElement | null>(null);
  const id = typeof obj.page === 'string' ? obj.page : '';
  const version = typeof obj.version === 'number' ? obj.version : 1;
  const [fetched, setFetched] = useState<Fetch>({ state: 'pending' });
  const [srcDoc, setSrcDoc] = useState('');
  const [timedOut, setTimedOut] = useState(false);
  const [slow, setSlow] = useState(false);
  const loaded = useRef(false);
  const nonce = useRef<string>('');
  if (!nonce.current) nonce.current = mintNonce();
  const frameEl = useRef<HTMLIFrameElement | null>(null);
  const bridge = useRef<PageBridge | null>(null);
  const lastBeat = useRef(0);
  const pointAllowed = useRef(pointLimiter());
  const silentTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(silentTimer.current), []);
  // the anchor nearest the top of the user's view, once it has stayed put for
  // VIEW_SETTLE_MS: the voice's own smooth scroll passes several anchors on
  // its way and none of those is where the user is looking
  const [viewing, setViewing] = useState<string | null>(null);
  const viewTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(viewTimer.current), []);
  const [dead, setDead] = useState(false);

  useEffect(() => {
    let live = true;
    setFetched({ state: 'pending' });
    setSlow(false);
    setDead(false);
    const timer = setTimeout(() => { if (live) setSlow(true); }, FETCH_DEADLINE_MS);
    fetchPage(id, version).then(
      (html) => { if (live) setFetched({ state: 'ok', html }); },
      () => { if (live) setFetched({ state: 'failed' }); },
    ).finally(() => clearTimeout(timer));
    return () => { live = false; clearTimeout(timer); };
  }, [id, version]);

  // A fragment that could navigate its frame is never mounted (`NAVIGATING`).
  const refused = fetched.state === 'ok' && navigatingElements(fetched.html).length > 0;
  const html = fetched.state === 'ok' && !refused ? fetched.html : '';

  // Rebuilt only when the page itself changes. A theme or light-scope change
  // is NOT a rebuild: that reloads the frame and loses the slide, the
  // highlight and the scroll. It is sent to the live kit instead (below).
  useLayoutEffect(() => {
    if (!html.trim()) return;
    const next = pageDocFor(html, host.current, nonce.current);
    setSrcDoc((prev) => (prev === next ? prev : next));
  }, [html]);

  // The new theme, resolved off the host and swapped into the live frame.
  // Also run when the kit reports ready (`pushTokens` in onReady): a theme
  // that changed while the frame was loading was baked into the document
  // before it moved.
  const pushTokens = useCallback(() => {
    const b = bridge.current;
    if (b?.ready) b.post({ t: 'theme', css: tokensCss(host.current) });
  }, []);
  useLayoutEffect(() => { pushTokens(); }, [theme, scope, pushTokens]);

  useLayoutEffect(() => {
    if (!srcDoc) return undefined;
    loaded.current = false;
    setTimedOut(false);
    const timer = setTimeout(() => {
      if (!loaded.current) setTimedOut(true);
    }, LOAD_DEADLINE_MS);
    return () => clearTimeout(timer);
  }, [srcDoc]);

  const onLoad = useCallback(() => {
    loaded.current = true;
    setTimedOut(false);
    clearTimeout(viewTimer.current);
    setViewing(null);
    bridge.current?.close();
    bridge.current = null;
    const target = frameEl.current?.contentWindow;
    if (!target) return;
    const mine = () => bridge.current === b;
    const b: PageBridge = connectPageFrame(target, {
      // the cue runner holds the latest cue until the kit can take it
      onReady: () => {
        if (!mine()) return;
        lastBeat.current = Date.now();
        pushTokens();
        cueRunner.attach(b);
      },
      onBeat: () => { if (mine()) lastBeat.current = Date.now(); },
      // a cue for an anchor this page lacks: logged, nothing changed
      onMiss: (anchor) => connection?.pageLog('page_cue_miss', { page: id, id: anchor }),
      // the kit caught an error: logged, the page stays as it is, and
      // cues to it are dropped (design §7.3)
      onError: (message) => {
        connection?.pageLog('page_kit_error', { page: id, message });
        if (mine()) cueRunner.attach(null);
      },
      // pointing back (design §6.5): ids only, at most four a second; the
      // Mac checks each against the page's manifest before it is used
      onPoint: (anchor, how) => {
        if (!mine() || !pointAllowed.current()) return;
        connection?.act('page.point', { page: id, id: anchor, how });
      },
      onView: (anchor) => {
        if (!mine()) return;
        clearTimeout(viewTimer.current);
        viewTimer.current = setTimeout(() => { if (mine()) setViewing(anchor); }, VIEW_SETTLE_MS);
      },
    });
    bridge.current = b;
    clearTimeout(silentTimer.current);
    silentTimer.current = setTimeout(() => {
      if (mine() && !b.ready) connection?.pageLog('page_kit_silent', { page: id, after_ms: KIT_SILENT_MS });
    }, KIT_SILENT_MS);
  }, [id, pushTokens]);

  // The heartbeat watchdog: once the kit has said ready, three missed
  // beats remove the frame and show the plain form.
  useEffect(() => {
    if (!srcDoc || dead) return undefined;
    const timer = setInterval(() => {
      const b = bridge.current;
      if (!b || !b.ready) return;
      const quiet = Date.now() - lastBeat.current;
      if (quiet <= BEAT_DEADLINE_MS) return;
      clearInterval(timer);
      cueRunner.attach(null);
      b.close();
      bridge.current = null;
      connection?.pageLog('page_frame_dead', { page: id, after_ms: quiet });
      setDead(true);
    }, WATCH_EVERY_MS);
    return () => clearInterval(timer);
  }, [srcDoc, dead, id]);

  // Where the voice has this page, as the Mac holds it (`scratchpad.page`).
  const position = useAgents((s) => {
    const p = (s.data?.scratchpad as { page?: PagePosition } | undefined)?.page;
    return p && p.id === id ? p : null;
  });

  // The pointed outline lasts while the Mac holds the pointing: once the user's
  // turn has carried it, `pointed` goes null and the kit drops the outline
  // (design §6.5). A point the Mac refused never set it, so nothing clears.
  const heldPoint = position?.pointed ?? null;
  const lastHeld = useRef<string | null>(null);
  useEffect(() => {
    if (lastHeld.current && !heldPoint) bridge.current?.post({ t: 'point-clear' });
    lastHeld.current = heldPoint;
  }, [heldPoint]);

  // A hand scroll away from the step is the `viewing` facet of the
  // `browser:` marker (§8.6) — beside `scratchpad: page "<title>"`. Where
  // the voice has scrolled the page itself is not news, so it says nothing.
  useViewFacet('scratchpad.view',
    viewing && !dead && viewing !== (position?.at ?? null) ? `viewing ${viewing}` : null);

  // Arrow keys turn an explainer's slides without a click first. The kit's
  // own listener only hears keys once the frame has focus; until then they
  // land on the host window, so the host forwards them. Not when focus is
  // in something editable or a widget that owns arrows, nor over an overlay
  // that handles them itself. The kit ignores a step on a page that is not
  // in slide mode.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return;
      if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
      if (arrowsOwned(e.target)) return;
      const b = bridge.current;
      if (!b || !b.ready) return;
      if (b.post({ t: 'step', d: e.key === 'ArrowRight' ? 1 : -1 })) e.preventDefault();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  // Cues follow the voice whenever a page frame is mounted.
  useEffect(() => { wireCueRunner(); }, []);

  // A new document is a new frame: the old channel goes with it.
  useEffect(() => () => {
    if (bridge.current) cueRunner.attach(null);
    bridge.current?.close();
    bridge.current = null;
  }, [srcDoc]);

  const showFrame = fetched.state === 'ok' && !refused && !timedOut && !dead;
  // Within the fetch deadline nothing is shown rather than the plain form,
  // so a desk fetch (milliseconds) never flashes text before the page.
  const waiting = fetched.state === 'pending' && !slow;
  // The host div is always mounted so the preamble can read tokens off it
  // the moment the HTML lands; it holds the plain form until then.
  return (
    <div ref={host} className="h-full w-full" data-page-frame={refused ? 'refused' : dead ? 'dead' : fetched.state}>
      {waiting ? null : showFrame && srcDoc ? (
        <iframe
          key={srcDoc}
          ref={frameEl}
          title={typeof obj.title === 'string' && obj.title ? obj.title : 'page'}
          sandbox={SANDBOX}
          srcDoc={srcDoc}
          onLoad={onLoad}
          // The frame takes most of the viewport and scrolls inside itself:
          // the kit scrolls an anchor into view within it (design §6.4),
          // and nothing of the page's height reaches the host.
          className="block h-[78dvh] min-h-96 w-full border-0 bg-transparent"
        />
      ) : showFrame ? null : fallback}
    </div>
  );
}

export default PageFrame;
