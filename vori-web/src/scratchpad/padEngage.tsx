import { createContext, useContext, useEffect, useRef } from 'react';
import { brightBehindOpened } from '../app/glass';
import type { ReactNode } from 'react';
import { accentOf, useView } from '../store/view';
import { THEMES, themeId, type ThemeName } from '../themes/catalog';

/** The scratchpad's "the user is deliberately reading this" signal. The pane
 *  provides it; anything that takes the content over (an image's full-screen
 *  zoom, a diagram's viewer — all of them portal out of the pane through
 *  FullScreenOverlay) calls it on mount. The pane answers by pinning the
 *  render: no auto-close fires for it again until a new push. */
export const PadEngageContext = createContext<(() => void) | null>(null);

export function useEngageOnMount() {
  const engage = useContext(PadEngageContext);
  useEffect(() => { engage?.(); }, [engage]);
}

/** The palette scope the pad is reading in when it is not the app's own —
 *  the sun button's light reading mode — or undefined for "the app theme".
 *  A full-screen view portals to the body, out of the pane's subtree, so the
 *  DOM cannot carry the scope down to it; context can. */
export const PadThemeContext = createContext<string | undefined>(undefined);

/** True anywhere inside a PadScope, whether or not the pad is flipped: the
 *  sun button belongs to the pad, so a diagram in the transcript has none. */
export const InPadContext = createContext(false);

/** The opposite base to the app's, in whichever accent the app is wearing —
 *  the pad reads on the palette's own sheets, never a separate paper palette.
 *  Opposite, not "Light": when the app is already light a Light scope is
 *  identical to it and the sun button would change nothing on screen. */
export function padLightScope(resolvedTheme: ThemeName): ThemeName {
  return themeId(THEMES[resolvedTheme].mode === 'light' ? 'dark' : 'light', accentOf(resolvedTheme));
}

/** THE reader of the pad's light/dark preference: `useView.padLight`, which
 *  only the two sun buttons write. Called once per pane (PadScope below) and
 *  handed down through PadThemeContext — nothing else reads the store for
 *  this, and nothing takes a `light` prop. */
export function usePadScopeSource(): string | undefined {
  return useView((s) => (s.padLight ? padLightScope(s.resolvedTheme) : undefined));
}

/** What a renderer, full-screen view or other portal inside a pad reads to
 *  know the palette it is drawing in: `light-<accent>` or undefined (the app
 *  theme). Outside any pad it is undefined, so a diagram in the transcript
 *  is unaffected by the pad's choice. */
export function usePadScope(): string | undefined {
  return useContext(PadThemeContext);
}

/** Whether a pad box shows anything: text, or an image, diagram, canvas or editor. */
function padHasContent(el: HTMLElement): boolean {
  return (el.textContent ?? '').trim() !== ''
    || el.querySelector('img,svg,canvas,video,table,pre,.monaco-editor') !== null;
}

/** The pad's theme scope on the actual scrolling box: `data-theme` plus the
 *  ground it implies, and the context that carries the scope into portals.
 *  One component instead of five hand-written copies of the pair. The scope
 *  has to sit on the scrolling box itself (a box only paints its background
 *  across its own scrollport), which is why this renders the box rather than
 *  wrapping it. */
export function PadScope({ className = '', children, ...rest }: {
  className?: string;
  children: ReactNode;
  onScroll?: () => void;
  onPointerMove?: () => void;
}) {
  const scope = usePadScopeSource();
  const ref = useRef<HTMLDivElement | null>(null);
  // a light pad that is open, on screen AND showing something is bright behind
  // any overlay over it; glass goes solid while it is, and only then
  // (app/glass.ts). Closed, off screen or empty: the preference is ignored.
  useEffect(() => {
    const el = ref.current;
    if (!scope || !el || typeof IntersectionObserver !== 'function') return undefined;
    let seen = false;
    let release: (() => void) | null = null;
    const sync = () => {
      const bright = seen && padHasContent(el);
      if (bright && !release) release = brightBehindOpened();
      else if (!bright && release) { release(); release = null; }
    };
    const io = new IntersectionObserver((entries) => {
      seen = entries[entries.length - 1]?.isIntersecting === true;
      sync();
    });
    io.observe(el);
    const mo = typeof MutationObserver === 'function' ? new MutationObserver(sync) : null;
    mo?.observe(el, { childList: true, subtree: true, characterData: true });
    return () => { io.disconnect(); mo?.disconnect(); release?.(); };
  }, [scope]);
  return (
    <InPadContext.Provider value>
    <PadThemeContext.Provider value={scope}>
      <div
        ref={ref}
        data-theme={scope}
        className={`${className} ${scope ? 'bg-raised text-fg' : ''}`}
        {...rest}
      >
        {children}
      </div>
    </PadThemeContext.Provider>
    </InPadContext.Provider>
  );
}
