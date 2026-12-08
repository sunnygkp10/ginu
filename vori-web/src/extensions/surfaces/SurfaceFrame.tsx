/**
 * The surface sandbox (Extensions design §3.6.4, implementation task 22
 * `surfacesandbox`). One renderer, both modes: the scratchpad mounts this
 * for a `surface` push, and the Surfaces detail page mounts the same
 * component with the surface's own sample — never a fork.
 *
 * The security boundary is two things, and both are pinned by the test
 * beside this file:
 *
 *   1. **`sandbox` with no `allow-same-origin`.** The attribute is exactly
 *      `allow-popups allow-popups-to-escape-sandbox` — the two tokens a
 *      link needs and nothing else. That gives the document an opaque
 *      origin and disables script execution in the browser, so "a surface
 *      runs nothing" is enforced by the platform rather than by our
 *      save-time checker: even a `<script>` that slipped past the checker
 *      cannot run. No `allow-same-origin` means no access to the host page,
 *      no cookies, no storage, nothing of vori's state. No `allow-forms`,
 *      no `allow-modals`, and no `allow-top-navigation` — a link can never
 *      replace the app.
 *   2. **A Content Security Policy inside the document.** Kept even though
 *      scripts are impossible, and this comment exists so a later reader
 *      does not delete it as belt-and-braces: CSS reaches the network with
 *      no JavaScript at all (`background-image: url(…)`, `@import`,
 *      `@font-face src`), a surface can arrive inside a pack somebody else
 *      authored, and `default-src 'none'` is a default-deny that covers the
 *      CSS capability nobody has invented yet.
 *
 * Tokens have to be INJECTED because CSS custom properties do not cross a
 * document boundary: a surface writing `color: var(--fg-muted)` would
 * otherwise get nothing. So the preamble resolves the active theme's values
 * off this component's own host element and writes them into the document,
 * ahead of the surface's own `<style>`. The token NAMES come from
 * `design-tokens.json` — the one extraction `lint-colors`, `lint-type` and
 * the Python save-time checker already share (design §3.6.5.1), so this is
 * a fourth consumer of that list and never a second copy of it.
 *
 * Reading the values off the host element rather than the document root is
 * the same rule Mermaid follows (`scratchpad/Mermaid.tsx`): the scratchpad's
 * light reading mode scopes `data-theme` well below the root, and its zoom
 * wrapper redefines the type ramp in scope. Both only reflect onto a
 * descendant, so the preamble is rebuilt from where the frame actually
 * sits, whenever the theme, the reading mode or the zoom changes.
 */

import { useCallback, useLayoutEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import type { Component } from 'vori-types';
import tokens from '../../../design-tokens.json';
import { ROLE_CLASS } from '../../app/type';
import type { TypeRole } from '../../app/type';
import { useView } from '../../store/view';
import { usePadScope } from '../../scratchpad/padEngage';

/** The sandbox attribute, exactly. Two tokens: `allow-popups` so an anchor
 *  can open at all, and `allow-popups-to-escape-sandbox` so the tab it
 *  opens is an ordinary page rather than another opaque-origin one. */
export const SANDBOX = 'allow-popups allow-popups-to-escape-sandbox';

/** The in-document CSP. `default-src 'none'` closes connect-src, font-src,
 *  frame-src and the rest by inheritance, so there is no network of any
 *  kind; `style-src 'unsafe-inline'` is what lets the surface's own
 *  `<style>` work (inline style is the whole mechanism here, and with no
 *  script there is nothing for a style injection to escalate into); and
 *  `img-src data:` permits an inline image and nothing remote. */
export const CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:";

/** How long the frame gets to fire `load` before the host gives up and
 *  shows the plain form. A `srcdoc` document has no network to wait on, so
 *  this is a deadline for "something is wrong", not for "something is
 *  slow". */
export const LOAD_DEADLINE_MS = 3000;

/** `--bg`, `--fg-muted`, … — the custom properties a surface may reference,
 *  read off the generated token list rather than retyped. Colours arrive as
 *  `var(--x)`; durations and easings are already property names. */
const COLOR_VARS: string[] = Object.values(tokens.colors)
  .map((v) => /^var\((--[\w-]+)\)$/.exec(String(v))?.[1] ?? '')
  .filter(Boolean);
const MOTION_VARS: string[] = [...tokens.durations, ...tokens.easings];
const ROLES: string[] = Object.keys(tokens.typeRoles);

/** The rendered px of one type role AT THIS ELEMENT — the same measurement
 *  `app/type.ts` makes at the document root, taken in scope so the
 *  scratchpad's zoom wrapper and any nested `data-theme` are included. The
 *  `--fs-*` tokens are `calc()` expressions over other custom properties,
 *  so the value has to be forced through a real font-size to become a
 *  length; reading the property back gives the token stream instead. */
export function roleSize(host: Element, role: string): string {
  const probe = document.createElement('span');
  probe.style.position = 'absolute';
  probe.style.visibility = 'hidden';
  probe.style.fontSize = `var(--fs-${role})`;
  host.appendChild(probe);
  const px = parseFloat(getComputedStyle(probe).fontSize);
  probe.remove();
  return Number.isFinite(px) && px > 0 ? `${px}px` : `var(--fs-${role})`;
}

/** The trusted preamble: this window's resolved values for every token the
 *  save-time check allows a surface to name, the six type roles as both
 *  variables and classes, and the app's font stack. */
export function preamble(host: Element | null): string {
  const decls: string[] = [];
  if (host) {
    const css = getComputedStyle(host);
    for (const name of [...COLOR_VARS, ...MOTION_VARS]) {
      const value = css.getPropertyValue(name).trim();
      if (value) decls.push(`${name}: ${value};`);
    }
    for (const role of ROLES) decls.push(`--fs-${role}: ${roleSize(host, role)};`);
    const family = css.fontFamily.trim();
    if (family) decls.push(`--vori-font: ${family};`);
  }
  // `ROLE_CLASS` spells every class out — Tailwind only sees complete
  // strings, and so does `lint-colors`, which is why the class name comes
  // from the app's own map rather than being built by interpolation here.
  const roleClasses = ROLES
    .map((role) => `.${ROLE_CLASS[role as TypeRole]} { font-size: var(--fs-${role}); }`)
    .join('\n');
  return [
    `:root {\n${decls.map((d) => `  ${d}`).join('\n')}\n}`,
    'html, body { margin: 0; padding: 0; }',
    'body {',
    '  background: var(--bg-sheet);',
    '  color: var(--fg);',
    '  font-family: var(--vori-font, ui-sans-serif, system-ui, sans-serif);',
    '  font-size: var(--fs-body);',
    '}',
    'img { max-width: 100%; }',
    roleClasses,
  ].join('\n');
}

/** The whole document: policy first, then the trusted preamble, then the
 *  surface's own `<style>` and markup exactly as Python filled them. Order
 *  matters twice — the CSP has to precede anything it governs, and the
 *  preamble has to precede the surface's styles so the surface can override
 *  its own layout without being able to reach a token that isn't there. */
export function srcDocFor(doc: string, host: Element | null): string {
  return [
    '<!doctype html>',
    '<html><head>',
    '<meta charset="utf-8">',
    `<meta http-equiv="Content-Security-Policy" content="${CSP}">`,
    '<base target="_blank">',
    `<style>\n${preamble(host)}\n</style>`,
    '</head><body>',
    doc,
    '</body></html>',
  ].join('\n');
}

export function SurfaceFrame({ obj, fallback }: {
  obj: Component;
  /** the plain-text form of the same push. Passed in rather than built
   *  here so the deadline lands on exactly the path a thrown renderer
   *  already takes — `RenderErrorBoundary` → `TextFallback` — instead of
   *  being a second fallback mechanism (design §3.6.8's table). */
  fallback: ReactNode;
}) {
  const theme = useView((s) => s.resolvedTheme); // re-render with the new tokens
  // the pad's palette scope: a theme scope below the root, so a change means
  // the resolved tokens are different and the document has to be rebuilt.
  // Read from the pad (padEngage.ts), never passed in.
  const scope = usePadScope();
  const host = useRef<HTMLDivElement | null>(null);
  const [srcDoc, setSrcDoc] = useState('');
  const [timedOut, setTimedOut] = useState(false);
  const loaded = useRef(false);
  const doc = typeof obj.doc === 'string' ? obj.doc : '';

  // The three things that change what the document should say: its content,
  // the app theme, and the pad's light reading scope. Exactly Mermaid's
  // dependency list, for exactly its reason — a baked-in colour has to be
  // re-resolved when the palette under it moves.
  useLayoutEffect(() => {
    if (!doc.trim()) return;
    const next = srcDocFor(doc, host.current);
    setSrcDoc((prev) => (prev === next ? prev : next));
  }, [doc, theme, scope]);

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
  }, []);

  // An empty document is not a rendering failure — Python already rewrites
  // an empty fill to markdown — but if one ever arrives, the plain form is
  // still the honest thing to show.
  if (!doc.trim() || timedOut) return <>{fallback}</>;

  // `key` on the document, and the frame only once there IS one: Chrome does
  // not re-navigate a frame whose `srcdoc` attribute changes after it has
  // already loaded, so an iframe mounted empty and filled a tick later (the
  // preamble needs this host element to exist before it can read the theme
  // off it) stays blank forever. Keying it means every document — the first,
  // and each one a theme change produces — arrives on a frame that has the
  // attribute at birth. Measured in the browser, not assumed: without this
  // the pane rendered the tokens correctly into a document nothing showed.
  return (
    <div ref={host} className="h-full w-full">
      {srcDoc ? (
        <iframe
          key={srcDoc}
          title={typeof obj.title === 'string' && obj.title ? obj.title : `surface: ${String(obj.surface ?? '')}`}
          sandbox={SANDBOX}
          srcDoc={srcDoc}
          onLoad={onLoad}
          className="block h-full min-h-96 w-full border-0 bg-transparent"
        />
      ) : null}
    </div>
  );
}

export default SurfaceFrame;
