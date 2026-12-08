/**
 * FROSTED OVERLAYS (design-system redesign §4.5): the one place that decides
 * whether glass is on. It writes `data-glass="on" | "off"` on the root; the
 * CSS in glass.css reads that and nothing else, and components never look at
 * it (`Sheet level="overlay"` is the only door).
 *
 * Solid is the default. Glass is on only when none of these is true:
 *   - the browser cannot blur what is behind (`backdrop-filter`)
 *   - the layout is a phone: solid until the GPU cost is measured on a real
 *     iPhone (§4.5), which has not been done
 *   - the person asked for less transparency, more contrast, or forced colours
 *   - something bright sits behind: a scratchpad that is on screen in its light
 *     reading mode (the dark glass fails for all text over it; the preference
 *     alone, with the pad closed, is not a reason), or a full-screen image
 *   - the device is low-end: 4 cores or fewer, 4 GB or less, or Save-Data
 *   - the first glass overlay on this device, this app version, dropped frames
 *     (slowest 5% past 24 ms over about a second); remembered per version
 *
 * It never changes while an overlay is open: a change waits for the last one
 * to close, so nothing flickers.
 */

export interface GlassInputs {
  supported: boolean;
  desktop: boolean;
  reducedTransparency: boolean;
  moreContrast: boolean;
  forcedColors: boolean;
  /** a light-scoped pad is on screen, or a full-screen image or diagram is open
   *  (both register through `brightBehindOpened`; the stored light preference
   *  alone is not "behind": with the pad hidden nothing bright is there) */
  brightBehind: boolean;
  hardwareConcurrency?: number;
  deviceMemory?: number;
  saveData?: boolean;
  /** the stored frame probe says glass dropped frames on this device and version */
  probeFailed: boolean;
}

export type GlassState = 'on' | 'off';

/** the whole decision, as a pure function of what the device and the person say */
export function glassState(i: GlassInputs): GlassState {
  if (!i.supported || !i.desktop) return 'off';
  if (i.reducedTransparency || i.moreContrast || i.forcedColors) return 'off';
  if (i.brightBehind) return 'off';
  if (i.hardwareConcurrency !== undefined && i.hardwareConcurrency <= 4) return 'off';
  if (i.deviceMemory !== undefined && i.deviceMemory <= 4) return 'off';
  if (i.saveData) return 'off';
  if (i.probeFailed) return 'off';
  return 'on';
}

/** past this, the slowest 5% of frames mean glass is costing too much */
export const PROBE_P95_MS = 24;
export const PROBE_WINDOW_MS = 1000;
export const PROBE_KEY = 'vori.glass.probe';

/** the 95th percentile of a list of frame times */
export function p95(frames: readonly number[]): number {
  if (frames.length === 0) return 0;
  const sorted = [...frames].sort((a, b) => a - b);
  return sorted[Math.min(sorted.length - 1, Math.ceil(sorted.length * 0.95) - 1)];
}

function appVersion(): string {
  return typeof __VORI_WEB_BUILD__ === 'string' && __VORI_WEB_BUILD__ ? __VORI_WEB_BUILD__ : 'dev';
}

/** the remembered probe result for THIS app version: an update re-tests */
export function storedProbe(version: string = appVersion()): 'failed' | 'passed' | null {
  try {
    const raw = JSON.parse(localStorage.getItem(PROBE_KEY) || 'null') as { version?: string; failed?: boolean } | null;
    if (!raw || raw.version !== version) return null;
    return raw.failed ? 'failed' : 'passed';
  } catch {
    return null;
  }
}

function storeProbe(failed: boolean): void {
  try { localStorage.setItem(PROBE_KEY, JSON.stringify({ version: appVersion(), failed })); } catch { /* unavailable storage */ }
}

// -- the running controller ------------------------------------------------

const QUERIES = {
  desktop: '(min-width: 768px)',
  reducedTransparency: '(prefers-reduced-transparency: reduce)',
  moreContrast: '(prefers-contrast: more)',
  forcedColors: '(forced-colors: active)',
} as const;

let started = false;
let open = 0;
let bright = 0;
let pending = false;
let probe: { cancel: () => void } | null = null;
const media: Partial<Record<keyof typeof QUERIES, MediaQueryList>> = {};

function matches(key: keyof typeof QUERIES): boolean {
  return media[key]?.matches ?? false;
}

function inputs(): GlassInputs {
  const nav = navigator as Navigator & { deviceMemory?: number; connection?: { saveData?: boolean } };
  return {
    supported: typeof CSS !== 'undefined' && typeof CSS.supports === 'function'
      && (CSS.supports('backdrop-filter', 'blur(1px)') || CSS.supports('-webkit-backdrop-filter', 'blur(1px)')),
    desktop: matches('desktop'),
    reducedTransparency: matches('reducedTransparency'),
    moreContrast: matches('moreContrast'),
    forcedColors: matches('forcedColors'),
    brightBehind: bright > 0,
    hardwareConcurrency: nav.hardwareConcurrency,
    deviceMemory: nav.deviceMemory,
    saveData: nav.connection?.saveData === true,
    probeFailed: storedProbe() === 'failed',
  };
}

/** Recompute and write `data-glass`. While an overlay is open the change is
 *  held and applied when the last one closes. */
export function refreshGlass(): void {
  if (!started) return;
  if (open > 0) { pending = true; return; }
  pending = false;
  document.documentElement.dataset.glass = glassState(inputs());
}

function startProbe(): void {
  if (probe || storedProbe() !== null || typeof requestAnimationFrame !== 'function') return;
  const frames: number[] = [];
  let last = 0;
  let begin = 0;
  let raf = 0;
  const tick = (t: number) => {
    if (!begin) begin = t;
    if (last) frames.push(t - last);
    last = t;
    if (t - begin < PROBE_WINDOW_MS) { raf = requestAnimationFrame(tick); return; }
    probe = null;
    // the result is stored now and applied the next time no overlay is open
    storeProbe(p95(frames) > PROBE_P95_MS);
  };
  raf = requestAnimationFrame(tick);
  probe = { cancel: () => { cancelAnimationFrame(raf); probe = null; } };
}

/** `Sheet level="overlay"` calls this on mount; returns the cleanup. */
export function overlayOpened(): () => void {
  open += 1;
  if (document.documentElement.dataset.glass === 'on') startProbe();
  let done = false;
  return () => {
    if (done) return;
    done = true;
    open = Math.max(0, open - 1);
    if (open === 0) {
      // a probe cut short by the overlay closing measured nothing: try again next time
      probe?.cancel();
      if (pending) refreshGlass();
    }
  };
}

/** A full-screen image or diagram is showing: overlays go solid until it closes. */
export function brightBehindOpened(): () => void {
  bright += 1;
  refreshGlass();
  let done = false;
  return () => { if (!done) { done = true; bright = Math.max(0, bright - 1); refreshGlass(); } };
}

/** Wire the controller to the page. Call once at boot; returns a stop function. */
export function startGlass(): () => void {
  if (started) return () => {};
  started = true;
  const offs: Array<() => void> = [];
  if (typeof matchMedia === 'function') {
    for (const key of Object.keys(QUERIES) as Array<keyof typeof QUERIES>) {
      const q = matchMedia(QUERIES[key]);
      media[key] = q;
      q.addEventListener('change', refreshGlass);
      offs.push(() => q.removeEventListener('change', refreshGlass));
    }
  }
  refreshGlass();
  return () => {
    offs.forEach((f) => f());
    started = false;
    open = 0; bright = 0; pending = false;
    probe?.cancel();
    delete document.documentElement.dataset.glass;
  };
}
