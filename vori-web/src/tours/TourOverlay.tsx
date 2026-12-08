/**
 * The tour on screen (guided-tours design §3): a ring around the step's
 * target with a light scrim elsewhere, and a coach card. Mounted once in
 * App.tsx beside the other global overlays.
 * The page stays interactive — the ring and scrim take no pointer events,
 * like the info flyout — so a tour never traps the user. Finish is on the card
 * at every step; Esc is not bound, because Esc already means "close this"
 * to half the app and a tour must never end by accident either.
 * Navigation happens here and nowhere else in this feature, and only on a
 * step CHANGE of a run the server started (ADR 0038: a tour the user asked for
 * may move the page for its duration). If the user wanders off mid-step the
 * tour does not drag them back; the next step the user asks for moves the page.
 */

import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { connection } from '../connection/connection';
import { InfoPanel } from '../infopanel/InfoPanel';
import { infoContent } from '../infopanel/content';
import { phaseClass, usePresence } from '../app/motion';
import { useIsDesktop } from '../app/useBreakpoint';
import { useSession, useUpdates } from '../store/slices';
import { useViewFacet } from '../app/viewReport';
import { configureTourIO, currentStep, reportStep, useTour, type TourRun } from './store';
import type { ResolvedStep } from './types';
import { prefersReducedMotion } from '../app/reducedMotion';

/** How long a step's target may take to mount after a route change
 *  before the step is passed over (a screen still waiting on its slice). */
const FIND_MS = 2500;

/** The element a step rings: an explicit `data-tour`, else the region
 *  around that surface's ⓘ, else the routed content pane. Hidden copies
 *  (the outgoing half of a crossfade) are passed over. */
export function findTarget(target: string): HTMLElement | null {
  const visible = (el: Element | null): el is HTMLElement =>
    !!el && el instanceof HTMLElement && el.getClientRects().length > 0;
  const pick = (sel: string) => [...document.querySelectorAll(sel)].reverse().find(visible) ?? null;
  const own = pick(`[data-tour="${CSS.escape(target)}"]`);
  if (own) return own;
  const icon = pick(`[data-tour-icon="${CSS.escape(target)}"]`);
  if (icon) {
    const region = icon.closest('[data-tour-region]');
    if (visible(region)) return region;
    const main = icon.closest('main');
    if (visible(main)) return main;
  }
  return null;
}

interface Box { top: number; left: number; width: number; height: number }
const PAD = 6;

/** The ring's box: the target plus padding, kept inside the viewport so a
 *  full-height pane is outlined on all four sides rather than running off
 *  the bottom edge. */
export function ringStyle(box: Box): Box {
  const vw = typeof window === 'undefined' ? Infinity : window.innerWidth;
  const vh = typeof window === 'undefined' ? Infinity : window.innerHeight;
  const top = Math.max(2, box.top - PAD);
  const left = Math.max(2, box.left - PAD);
  const bottom = Math.min(vh - 2, box.top + box.height + PAD);
  const right = Math.min(vw - 2, box.left + box.width + PAD);
  return { top, left, width: Math.max(0, right - left), height: Math.max(0, bottom - top) };
}

/** Scroll the target into view — on a phone, into the free area ABOVE
 *  the docked strip (§4), which would otherwise cover the very thing
 *  being pointed at. `scroll-margin-bottom` is how scrollIntoView is told
 *  about the strip; it is set for the one call and put back. */
export function scrollTargetIntoView(el: HTMLElement, phone: boolean, reduced: boolean): void {
  const behavior: ScrollBehavior = reduced ? 'auto' : 'smooth';
  if (!phone) { el.scrollIntoView({ block: 'nearest', behavior }); return; }
  const strip = document.querySelector('.vori-tour-strip');
  const covered = strip ? strip.getBoundingClientRect().height : 0;
  const before = el.style.scrollMarginBottom;
  el.style.scrollMarginBottom = `${Math.ceil(covered) + PAD * 2}px`;
  el.scrollIntoView({ block: 'nearest', behavior });
  el.style.scrollMarginBottom = before;
}

function useTargetBox(run: TourRun | null, step: ResolvedStep | null, routeReady: boolean, phone: boolean): Box | null {
  // Tagged with the step it was measured for: the effect below clears it,
  // but only after the commit in which a new step first renders, and a box
  // left over from the step just left must not read as this one's — it
  // sent the report (and so the turn marker) ahead of the page moving.
  const [measured, setBox0] = useState<{ key: string; box: Box } | null>(null);
  const reduced = prefersReducedMotion();
  const key = run && step ? `${run.nonce}:${run.index}:${step.id}` : '';

  const setBox = (f: (b: Box | null) => Box | null) =>
    setBox0((m) => {
      const next = f(m && m.key === key ? m.box : null);
      return next ? (m && m.box === next ? m : { key, box: next }) : null;
    });

  useEffect(() => {
    setBox0(null);
    if (!key || !step || !routeReady) return;
    let raf = 0;
    let found: HTMLElement | null = null;
    const started = performance.now();
    let scrolled = false;
    const tick = () => {
      if (!found || !found.isConnected) found = findTarget(step.target);
      if (!found) {
        if (performance.now() - started > FIND_MS) { useTour.getState().passMissing(); return; }
        raf = requestAnimationFrame(tick);
        return;
      }
      if (!scrolled) {
        scrolled = true;
        scrollTargetIntoView(found, phone, reduced);
      }
      const r = found.getBoundingClientRect();
      setBox((b) => (b && b.top === r.top && b.left === r.left && b.width === r.width && b.height === r.height
        ? b : { top: r.top, left: r.left, width: r.width, height: r.height }));
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [key, routeReady, reduced, step, phone]);

  return measured && measured.key === key ? measured.box : null;
}

export function TourOverlay() {
  const run = useTour((s) => s.run);
  const slot = useSession((s) => s.data.tour);
  // the words are on the card whenever nobody is saying them: text mode,
  // or the landing, where nothing speaks until the user starts the conversation
  const textMode = useSession((s) => s.data.mic_attention === 'text' || s.data.landing === true);
  const isDesktop = useIsDesktop();
  const phone = !isDesktop;
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const [moreOpen, setMoreOpen] = useState(false);

  useEffect(() => {
    configureTourIO({
      command: (arg) => connection.act('session_command', { name: 'tour', arg }),
      report: (p) => connection.act('tour_step', p),
    });
  }, []);

  const current = useUpdates((s) => s.data.current);
  useEffect(() => { useTour.getState().adopt(slot, { phone, current }); }, [slot, phone, current]);

  const step = currentStep(run);
  const stepKey = run && step ? `${run.nonce}:${run.index}` : '';

  // Move the page — once per step, never in a fight with the user.
  const [movedFor, setMovedFor] = useState('');
  useLayoutEffect(() => {
    if (!stepKey || !step) return;
    if (movedFor === stepKey) return;
    setMovedFor(stepKey);
    setMoreOpen(false);
    if (step.route && pathname !== step.route) navigate(step.route);
  }, [stepKey, step, pathname, navigate, movedFor]);

  const routeReady = !!step && movedFor === stepKey && (!step.route || pathname === step.route);
  const box = useTargetBox(run, step, routeReady, phone);

  // Speak it once it is actually on screen: a step passed over for a
  // missing target never reaches the server, so it is never said.
  const reportedFor = useRef('');
  useEffect(() => {
    if (!run || !box || reportedFor.current === stepKey) return;
    reportedFor.current = stepKey;
    reportStep(run);
  }, [run, box, stepKey]);

  // The brain's turn marker carries where the tour is (design §2.6), so
  // "what does that mean?" is answered about the step on screen.
  useViewFacet('tour', run && step ? `tour ${run.index + 1}/${run.tour.steps.length} ${step.title}` : null);

  const open = !!run && !!step;
  const presence = usePresence(open, true);
  // the last step, held through the card's exit so it fades with words
  const held = useRef<{ run: TourRun; step: ResolvedStep } | null>(null);
  if (run && step) held.current = { run, step };
  if (!presence.mounted || !held.current) return null;
  const shown = held.current;
  const { index } = shown.run;
  const total = shown.run.tour.steps.length;
  const last = index === total - 1;
  const actions = useTour.getState();
  const info = shown.step.info ? infoContent()[shown.step.info] : null;

  return (
    <>
      {box && open && (
        <div
          aria-hidden
          data-testid="tour-ring"
          className="vori-tour-ring pointer-events-none fixed z-40 rounded-md"
          style={ringStyle(box)}
        />
      )}
      <section
        ref={presence.ref}
        role="dialog"
        aria-modal="false"
        aria-label={`${shown.run.tour.title}, step ${index + 1} of ${total}`}
        className={`vori-tour-card fixed z-50 flex flex-col gap-sm border border-line bg-overlay shadow-elev-overlay p-md ${phone ? 'vori-tour-strip' : 'rounded-md'} ${phaseClass('fade', presence.phase, presence.instant)}`}
      >
        <div className="flex items-baseline gap-sm">
          <span className="min-w-0 flex-1 truncate text-subhead text-fg">{shown.step.title}</span>
          <span className="shrink-0 font-mono text-label text-fg-faint">
            {shown.run.tour.kind === 'whats-new' ? `${shown.run.tour.title} · ` : ''}{index + 1} of {total}
          </span>
        </div>
        {/* the lead is being said aloud in voice mode; in text mode it is
            the only way the words arrive */}
        {textMode && <p className="text-body text-fg-muted">{shown.step.lead}</p>}
        {last && shown.run.tour.more && (
          <button type="button" className="vori-tap-min self-start text-body text-fg-faint hover:text-fg-muted"
                  onClick={() => { const more = shown.run.tour.more!; actions.finish(); navigate(more.route); }}>
            {shown.run.tour.more.label}
          </button>
        )}
        <div className="flex flex-wrap items-center gap-2xs">
          <button type="button" className="vori-tap-min rounded-sm px-sm py-2xs text-body text-fg-muted hover:text-fg disabled:opacity-50"
                  disabled={index === 0} onClick={actions.back}>Back</button>
          <button type="button" className="vori-tap-min rounded-sm px-sm py-2xs text-body text-fg-muted hover:text-fg"
                  onClick={actions.skip}>Skip</button>
          {info && (
            <button type="button" className="vori-tap-min rounded-sm px-sm py-2xs text-body text-fg-muted hover:text-fg"
                    onClick={() => setMoreOpen(true)}>More</button>
          )}
          <span className="flex-1" />
          <button type="button" className="vori-tap-min rounded-sm px-sm py-2xs text-body text-fg-muted hover:text-fg"
                  onClick={actions.finish}>Finish</button>
          <button type="button" className="vori-tap-min rounded-sm bg-fg px-md py-2xs text-body text-bg"
                  onClick={actions.next}>{last ? 'Done' : 'Next'}</button>
        </div>
      </section>
      {info && (
        <InfoPanel open={moreOpen && open} onClose={() => setMoreOpen(false)} title={info.title} markdown={info.markdown} />
      )}
    </>
  );
}
