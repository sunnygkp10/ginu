/**
 * Mermaid, lazy-loaded, themed with the token variables — no Mermaid default
 * colours (scratchpad addendum §4). Parse failure shows the exact source
 * that was attempted with Mermaid's own reason printed above it — never a
 * blank pane, never a guess at what went wrong. This is the one Mermaid
 * engine in the app: the `diagram` component and a ```mermaid fence inside
 * markdown both render through this file, so a fix or a failure looks the
 * same wherever the diagram came from.
 *
 * A diagram that reads fine in the pane is often unreadable once it has
 * twenty nodes, and the pane cannot grow. So every rendered diagram carries
 * a full-screen door: the same SVG, zoomable and pannable, on the house
 * modal (the task-detail overlay in TasksScreen is the pattern).
 */

import { Maximize2, Minus, Plus, RotateCcw } from 'lucide-react';
import { Skeleton } from '../components/SurfaceSkeleton';
import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { useViewFacet } from '../app/viewReport';
import { useLeaving } from '../app/motion';
import { CloseButton } from '../components/CloseButton';
import { IconButton, GHOST } from '../components/IconButton';
import { registerDiagram, useDiagramStage } from './diagramStage';
import { usePadScope } from './padEngage';
import { PadLightToggle } from './LightModeButton';
import { FullScreenOverlay } from './FullScreenOverlay';
import { useView } from '../store/view';
import { mermaidThemeVariables, stripDiagramColours } from './mermaidTheme';
import { ICON } from '../components/icons'

let seq = 0;

/** One import for every diagram on the page: a document with several fences
 *  mounts them all in the same tick, and each asking the module system for
 *  the same chunk separately is needless work. */
let mermaidModule: Promise<typeof import('mermaid')> | null = null;
const loadMermaid = () => (mermaidModule ??= import('mermaid'));

/** Reads off the element itself, not `document.documentElement`: the
 *  scratchpad's light reading mode (padread/padlight) scopes `data-theme`
 *  onto an ancestor well below the root, and a custom property only
 *  reflects that scope when computed on a descendant of it. Reading the
 *  root would always see the app's ambient theme, never the pad's own
 *  override. The scope's palette name is read the same way, because
 *  Mermaid's `darkMode` has to agree with the colours it is handed. */
function tokens(el: Element | null, fallbackTheme: string) {
  const start = el ?? document.documentElement;
  const css = getComputedStyle(start);
  const scope = start.closest('[data-theme]')?.getAttribute('data-theme') ?? fallbackTheme;
  const read = (name: string) => css.getPropertyValue(name).trim();
  return { vars: mermaidThemeVariables(read, scope), sunken: read('--bg-sunken') };
}

/** `mermaid.initialize` is global and `render` is async, so two diagrams
 *  drawing at once (the pane's and its full-screen twin, or two fences in one
 *  document, or a theme switch landing mid-render) could each draw with the
 *  other's palette. One at a time, each with its own initialise. */
let drawing: Promise<unknown> = Promise.resolve();
function drawSerially<T>(job: () => Promise<T>): Promise<T> {
  const run = drawing.then(job, job);
  drawing = run.catch(() => undefined);
  return run;
}

const MIN_ZOOM = 0.25;
const MAX_ZOOM = 8;
const clamp = (n: number) => Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, n));

/** The full-screen reader: one SVG, wheel to zoom, drag to pan, Esc out.
 *  Transform only — the SVG is never re-rendered, so zooming costs nothing
 *  and stays crisp at any scale. */
function FullScreen({ svg, title, onClose }: {
  svg: string;
  title?: string;
  onClose: () => void;
}) {
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const drag = useRef<{ x: number; y: number; px: number; py: number } | null>(null);
  const stage = useRef<HTMLDivElement>(null);

  const reset = useCallback(() => { setZoom(1); setPan({ x: 0, y: 0 }); }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === '0') reset();
      if (e.key === '+' || e.key === '=') setZoom((z) => clamp(z * 1.2));
      if (e.key === '-') setZoom((z) => clamp(z / 1.2));
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [reset]);

  // Non-passive, because the wheel must not also scroll whatever is behind
  // the modal. React's onWheel is registered passive and cannot preventDefault.
  useEffect(() => {
    const el = stage.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      // proportional to the gesture, not a fixed jump per event: a trackpad
      // fires dozens of small deltas and a fixed step made it lurch
      setZoom((z) => clamp(z * Math.exp(-e.deltaY * 0.0015)));
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  }, []);

  return (
    <FullScreenOverlay
      title={title || 'diagram'}
      onClose={onClose}
      footer="scroll to zoom · drag to pan · double-click or 0 to reset · Esc to close"
      controls={
        <>
          <IconButton size="compact" variant="ghost" tooltip={false} label="zoom out" onClick={() => setZoom((z) => clamp(z / 1.2))}>
            <Minus size={ICON.inline} strokeWidth={1.5} />
          </IconButton>
          <span className="w-12 text-center font-mono text-body text-fg-muted">
            {Math.round(zoom * 100)}%
          </span>
          <IconButton size="compact" variant="ghost" tooltip={false} label="zoom in" onClick={() => setZoom((z) => clamp(z * 1.2))}>
            <Plus size={ICON.inline} strokeWidth={1.5} />
          </IconButton>
          <IconButton size="compact" variant="ghost" tooltip={false} label="reset view" onClick={reset} className="ml-2xs">
            <RotateCcw size={ICON.inline} strokeWidth={1.5} />
          </IconButton>
          <PadLightToggle />
          <CloseButton
            onClose={onClose}
            ariaLabel="close full screen"
            size={ICON.inline}
            className="ml-2xs"
            desktopClassName={`${GHOST} rounded-sm p-xs`}
          />
        </>
      }
    >
      <div
        ref={stage}
        className="relative h-full min-h-0 overflow-hidden"
        style={{ cursor: drag.current ? 'grabbing' : 'grab', touchAction: 'none' }}
        onPointerDown={(e) => {
          drag.current = { x: e.clientX, y: e.clientY, px: pan.x, py: pan.y };
          (e.target as Element).setPointerCapture?.(e.pointerId);
        }}
        onPointerMove={(e) => {
          const d = drag.current;
          if (!d) return;
          setPan({ x: d.px + (e.clientX - d.x), y: d.py + (e.clientY - d.y) });
        }}
        onPointerUp={() => { drag.current = null; }}
        onPointerCancel={() => { drag.current = null; }}
        onDoubleClick={reset}
      >
        <div
          data-testid="fs-svg"
          className="absolute inset-0 flex items-center justify-center p-3xl [&_svg]:!max-w-none [&_svg]:h-auto [&_svg]:w-auto"
          style={{
            transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
            transformOrigin: 'center center',
          }}
          dangerouslySetInnerHTML={{ __html: svg }}
        />
      </div>
    </FullScreenOverlay>
  );
}

export default function Mermaid({ source, title }: {
  source: string;
  title?: string;
}) {
  const [svg, setSvg] = useState<string | null>(null);
  const [failReason, setFailReason] = useState<string | null>(null);
  // also the token source for `tokens()` below, in every branch this
  // component returns — see its own comment for why it can't be the root.
  const host = useRef<HTMLDivElement>(null);
  const theme = useView((s) => s.resolvedTheme); // re-render with the new tokens
  // The pad's palette scope (padEngage.ts), a redraw trigger and nothing
  // more: the SVG bakes computed colours in at render time, so a toggle of
  // the pad's theme needs a fresh `mermaid.render` to pick the new ones up
  // through `host`. Context, not a prop, so a toggle redraws this card IN
  // PLACE — a prop threaded through MarkdownView's component map remounted
  // every fence on each toggle.
  const scope = usePadScope();

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const mermaid = (await loadMermaid()).default;
        // measured text needs the face it will be drawn in
        await document.fonts?.ready;
        if (cancelled) return;
        const { vars, sunken } = tokens(host.current, theme);
        const drawn = await drawSerially(async () => {
          mermaid.initialize({
            startOnLoad: false,
            securityLevel: 'strict',
            theme: 'base',
            themeVariables: vars,
            // the source may not reconfigure what the theme owns
            secure: ['secure', 'securityLevel', 'startOnLoad', 'maxTextSize', 'theme', 'themeVariables', 'themeCSS', 'fontFamily'],
            // Sankey ignores themeVariables for its ribbons and paints them
            // from d3's Tableau palette instead; linkColor is the one door it
            // leaves open. The node fills and the blend mode are CSS, in
            // index.css, because there is no config for either.
            sankey: { linkColor: vars.lineColor },
          });
          return mermaid.render(`sp-mermaid-${++seq}`, stripDiagramColours(source, sunken));
        });
        if (!cancelled) { setSvg(drawn.svg); setFailReason(null); }
      } catch (e) {
        // The reason, not just the fallback: a swallowed parse error means
        // the sender sees raw text and has to guess which line was wrong.
        // Mermaid's message names the line and the character, and the
        // failure view below prints it beside the source rather than
        // hiding it in the console.
        const why = e instanceof Error ? e.message : String(e);
        console.error('[scratchpad] mermaid refused this diagram:\n' + why + '\n--- source ---\n' + source);
        if (!cancelled) setFailReason(why);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [source, theme, scope]);

  // The pane header owns the full-screen button (diagramStage.ts), so the
  // renderer's job is to keep that header told what it is looking at.
  // Stable per instance, and there can be two of us: the CrossFade keeps the
  // outgoing pane mounted while the incoming one renders.
  const me = useId();
  // A renderer in the outgoing crossfade layer is a ghost: it must not take
  // the stage back from whatever replaced it (motion.tsx, `Leaving`).
  const leaving = useLeaving();
  const publish = useDiagramStage((s) => s.publish);
  const withdraw = useDiagramStage((s) => s.withdraw);
  // `open` is only ours while we hold the stage — otherwise the outgoing
  // renderer would mirror the incoming one's modal and portal a duplicate
  const stageOpen = useDiagramStage((s) => s.open && s.owner === me);
  const setStageOpen = useDiagramStage((s) => s.setOpen);
  // This card opens ITSELF (click, Enter, double-click). The stage only
  // drives the header button, and it names one owner — the last diagram to
  // finish drawing — which is the wrong one in a document with several.
  const [ownOpen, setOwnOpen] = useState(false);
  const open = ownOpen || stageOpen;
  const close = () => { setOwnOpen(false); if (stageOpen) setStageOpen(false); };
  useEffect(() => {
    if (leaving || svg === null) return;
    return registerDiagram(me, { rect: () => host.current?.getBoundingClientRect() ?? null, open: () => setOwnOpen(true) });
  }, [me, leaving, svg]);
  useEffect(() => {
    if (leaving) return;
    if (svg !== null && failReason === null) publish(me, svg, title);
    else withdraw(me);
  }, [me, leaving, svg, failReason, title, publish, withdraw]);
  useEffect(() => {
    if (leaving) return;
    return () => withdraw(me);
  }, [me, leaving, withdraw]);
  // the one state the route could never show: a modal over everything
  useViewFacet('fullscreen', open ? 'diagram FULL SCREEN (modal over the page)' : null);

  if (failReason !== null) {
    return (
      <div ref={host} className="flex flex-col gap-sm rounded-md border border-line p-md">
        <div className="font-mono text-label" style={{ color: 'var(--error)' }}>{failReason}</div>
        <pre className="overflow-x-auto whitespace-pre-wrap rounded-md bg-raised p-md font-mono text-body text-fg-muted">
          {source}
        </pre>
      </div>
    );
  }
  if (svg === null) {
    return <div ref={host}><Skeleton className="h-32" /></div>;
  }
  return (
    <>
      {/* The whole card is the button, the way an image is: one click opens
          it, Enter opens it, a double-click still does. The chip names the
          action; it sits in its own short row at the top of the card, above
          the drawing and never over it, pinned there so a tall
          diagram scrolled to its bottom still shows it (diagramStage.ts says
          why the old hover button was removed). Hover or focus shows it on a
          pointer device; a touch screen has no hover, so it is always there. */}
      <div
        ref={host}
        role="button"
        tabIndex={0}
        aria-label="open diagram full screen"
        className="group cursor-zoom-in overflow-auto rounded-md bg-sunken p-lg focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-focus [&_svg]:max-w-full"
        onClick={() => setOwnOpen(true)}
        onDoubleClick={() => setOwnOpen(true)}
        onKeyDown={(e) => {
          if (e.target === e.currentTarget && (e.key === 'Enter' || e.key === ' ')) {
            e.preventDefault();
            setOwnOpen(true);
          }
        }}
      >
        <div className="sticky top-0 z-10 flex justify-end bg-sunken pb-xs">
          <span
            className="pointer-events-none flex items-center gap-2xs rounded-sm border border-line bg-raised px-sm py-2xs font-mono text-label text-fg-muted opacity-0 group-hover:opacity-100 group-focus-visible:opacity-100 [@media(hover:none)]:opacity-100"
            style={{ transitionProperty: 'opacity', transitionDuration: 'var(--dur-micro)', transitionTimingFunction: 'var(--ease-enter)' }}
          >
            <Maximize2 size={ICON.inline} strokeWidth={1.5} />
            <span>expand</span>
          </span>
        </div>
        <div dangerouslySetInnerHTML={{ __html: svg }} />
      </div>
      {/* FullScreen (via FullScreenOverlay) portals itself to the body: the
          scratchpad animates with a transform, and a transformed ancestor
          makes `position: fixed` resolve against IT rather than the
          viewport — the modal would be trapped inside the pane it is
          trying to escape. */}
      {open && <FullScreen svg={svg} title={title} onClose={close} />}
    </>
  );
}
