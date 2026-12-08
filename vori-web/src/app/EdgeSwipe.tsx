/**
 * The phone's left-edge back swipe (mobile nav v2 C4). Both native shells
 * leave the OS's own back gesture off — Android excludes the whole WebView
 * from it, iOS has `allowsBackForwardNavigationGestures` false — because an
 * OS recognizer over the full-width `PaneSwipe` track stole its drags. So
 * the gesture lives here, once, in the page: a 20px strip down the left edge
 * that owns only drags beginning inside it. A start anywhere else, x > 20,
 * belongs to whatever is under the finger.
 *
 * Between the top bar and the bottom chrome only: the bar's own back arrow
 * sits in the first 20px and must stay tappable, and the strip's own tap
 * target is the bottom chrome. Not rendered on Home (nothing to go back to).
 */

import { useRef } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { goBack } from './phoneNav';
import { useIsDesktop } from './useBreakpoint';

const EDGE_PX = 20;
const TRAVEL_PX = 60;
const DRIFT_PX = 30;

export function EdgeSwipe() {
  const isDesktop = useIsDesktop();
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const start = useRef<{ x: number; y: number; done: boolean } | null>(null);

  if (isDesktop || pathname === '/') return null;

  return (
    <div
      data-edge-swipe
      aria-hidden
      className="fixed left-0 z-30"
      style={{
        width: EDGE_PX,
        top: 'var(--phone-topbar-h, 56px)',
        bottom: 'var(--phone-tabbar-h, 112px)',
        touchAction: 'none',
      }}
      onPointerDown={(e) => {
        if (e.clientX > EDGE_PX) return;
        start.current = { x: e.clientX, y: e.clientY, done: false };
        (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId);
      }}
      onPointerMove={(e) => {
        const s = start.current;
        if (!s || s.done) return;
        if (e.clientX - s.x >= TRAVEL_PX && Math.abs(e.clientY - s.y) < DRIFT_PX) {
          s.done = true;
          goBack(navigate, pathname);
        }
      }}
      onPointerUp={() => { start.current = null; }}
      onPointerCancel={() => { start.current = null; }}
    />
  );
}
