/**
 * The ⓘ that sits beside a section heading and opens the InfoPanel for
 * that surface (extensions/ExtensionsScreen.tsx's own flyout toggle is
 * the precedent for size/weight — this is the same quiet affordance,
 * generalised). The only thing a caller supplies is `surface`; the icon
 * owns its own open state and reads its title/markdown out of
 * content.ts, so wiring a new spot is one line and never touches
 * InfoPanel directly. Sits inline next to a heading (e.g. `<Breadcrumb
 * /><InfoIcon surface="tasks" />`) — it's a plain flex sibling, so it
 * never shifts or wraps the heading it sits next to.
 */

import { useState } from 'react';
import { useInRouterContext, useLocation } from 'react-router-dom';
import { Info } from 'lucide-react';
import { phoneChromeFor } from '../app/phoneChrome';
import { useIsDesktop } from '../app/useBreakpoint';
import { InfoPanel } from './InfoPanel';
import { infoContent, type InfoSurface } from './content';
import { TourReplayLink } from '../tours/EntryPoints';
import { AskVoriButton } from '../help/AskVoriButton';
import { ICON } from '../components/icons'

/** On a phone the top bar carries the page's ⓘ (mobile nav v2 §1), so the
 *  same surface's ⓘ inside the page steps aside: one page, one ⓘ. A ⓘ for any
 *  other surface — a modal's, the scratchpad's — is untouched. The bar's own
 *  passes `inBar`. */
export function InfoIcon({ surface, inBar = false }: { surface: InfoSurface; inBar?: boolean }) {
  const inRouter = useInRouterContext();
  return inRouter && !inBar ? <PageInfoIcon surface={surface} /> : <InfoButton surface={surface} />;
}

function PageInfoIcon({ surface }: { surface: InfoSurface }) {
  const { pathname } = useLocation();
  const isDesktop = useIsDesktop();
  if (!isDesktop && phoneChromeFor(pathname).infoSurface === surface) return null;
  return <InfoButton surface={surface} />;
}

function InfoButton({ surface }: { surface: InfoSurface }) {
  const [open, setOpen] = useState(false);
  const entry = infoContent()[surface];
  // onboarding is a first run, not a session yet: nothing to ask, no tour
  const inSession = !surface.startsWith('onboarding-');
  return (
    <>
      <button
        type="button"
        aria-label={`about ${entry.title}`}
        // what a guided tour step on this surface rings the region of
        data-tour-icon={surface}
        onClick={() => setOpen(true)}
        // a 15px glyph with a 44px hit area (mobile-view R6) — the one
        // class fixes every ⓘ in the app at once
        className="vori-tap-min shrink-0 text-fg-faint transition hover:text-fg-muted"
      >
        <Info size={ICON.inline} strokeWidth={1.5} />
      </button>
      <InfoPanel open={open} onClose={() => setOpen(false)} title={entry.title} markdown={entry.markdown}
        // the quiet replay, beside the help it belongs with — not during
        // onboarding, which is a first run that is not a session yet
        footer={inSession ? <TourReplayLink onStart={() => setOpen(false)} /> : undefined}
        // Ask vori closes the panel once the turn is sent (decision 5): the
        // answer lands in the transcript the panel would otherwise cover
        titleAction={inSession ? <AskVoriButton target={{ surface }} onSent={() => setOpen(false)} /> : undefined} />
    </>
  );
}
