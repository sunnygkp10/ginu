/**
 * The cue runner (htmlpad §4.6): fires the page's cue marks against the
 * playout clock, and is the one door a cue reaches the page frame by.
 *
 * - For the sentence being spoken, every mark whose seconds have been
 *   heard fires, once, in order.
 * - When the sentence changes, any unfired marks of the previous one fire
 *   first, so a mark is never skipped because its sentence was short.
 * - Firing is one function, `fireCue(id, {instant})`. With no page frame
 *   mounted, or one still loading, only the latest id is kept, and applied
 *   when the frame says `ready`: a cue is a state, so the latest one is all
 *   a late page needs.
 * - When the Mac says the explanation was cut off (`scratchpad.page`
 *   status `frozen`), the page snaps back to where the listener heard it
 *   stop, instantly — even if this client's clock ran a mark ahead.
 *
 * What a cue does to the page is the kit's business; this knows nothing
 * about highlighting or steps.
 */
import type { PagePosition } from 'vori-types';
import { useAgents, useConversation } from '../store/slices';
import type { PageBridge } from './bridge';
import { playoutClock, sentenceKey, wirePlayoutClock, type SentenceKey } from './playoutClock';

export type Mark = [number, string];

export interface CueRunnerDeps {
  /** seconds into sentence `key` the listener hears now, or null */
  position(key: SentenceKey | null): number | null;
  /** schedule a re-check; returns a cancel */
  later(ms: number, fn: () => void): () => void;
}

export interface CueRunner {
  /** The sentence now playing and its marks. */
  setSentence(key: SentenceKey | null, marks: Mark[] | undefined): void;
  /** Fire whatever is due now. Called on every clock change. */
  check(): void;
  /** The Mac's page position changed. */
  setPage(page: PagePosition | null | undefined, speaking: boolean): void;
  fireCue(id: string, opts?: { instant?: boolean }): void;
  /** The mounted frame's bridge, once its kit is ready; null when gone. */
  attach(bridge: PageBridge | null): void;
  /** The id waiting for a frame, if any (for tests and diagnostics). */
  pending(): string | null;
}

export function createCueRunner(deps: CueRunnerDeps): CueRunner {
  let key: SentenceKey | null = null;
  let marks: Mark[] = [];
  let fired = 0;                       // marks of this sentence fired, in order
  let frame: PageBridge | null = null;
  let waiting: { id: string; instant: boolean } | null = null;
  let lastFired: string | null = null;
  let lastFrozenAt: string | null = null;
  let pageId: string | null = null;
  let cancel: (() => void) | null = null;

  function fireCue(id: string, opts?: { instant?: boolean }) {
    const instant = opts?.instant === true;
    lastFired = id;
    if (frame && frame.ready && frame.post(instant ? { t: 'cue', id, instant } : { t: 'cue', id })) {
      waiting = null;
      return;
    }
    waiting = { id, instant };
  }

  function check() {
    if (cancel) { cancel(); cancel = null; }
    if (key === null || fired >= marks.length) return;
    const pos = deps.position(key);
    if (pos === null) return;
    while (fired < marks.length && marks[fired][0] <= pos) {
      fireCue(marks[fired][1]);
      fired += 1;
    }
    if (fired < marks.length) {
      // the clock interpolates between level frames, so the next mark is
      // also checked on time rather than at the next frame
      const ms = Math.max(10, (marks[fired][0] - pos) * 1000);
      cancel = deps.later(ms, check);
    }
  }

  return {
    setSentence(next, nextMarks) {
      if (next === key) {
        // the same sentence re-published: keep what has fired
        if (nextMarks && nextMarks.length !== marks.length) marks = sorted(nextMarks);
        check();
        return;
      }
      // a new sentence: the old one's unfired marks first, in order
      while (fired < marks.length) {
        fireCue(marks[fired][1]);
        fired += 1;
      }
      key = next;
      marks = sorted(nextMarks ?? []);
      fired = 0;
      check();
    },
    check,
    setPage(page, speaking) {
      const id = page?.id ?? null;
      if (id !== pageId) {
        // another page (or none): nothing fired for the last one applies
        pageId = id;
        lastFired = null;
        waiting = null;
      }
      if (!page || !page.at) {
        if (!page || page.status !== 'frozen') lastFrozenAt = null;
        return;
      }
      if (page.status === 'frozen') {
        // snap to where it was heard to stop, once per freeze
        if (lastFrozenAt !== page.at || lastFired !== page.at) {
          lastFrozenAt = page.at;
          // the cut sentence's marks are void: what was not heard never fires
          fired = marks.length;
          fireCue(page.at, { instant: true });
        }
        return;
      }
      lastFrozenAt = null;
      // no clock to fire by (text mode, a sentence with no marks between
      // replies): the Mac's position is the page's
      if (!speaking && page.at !== lastFired) fireCue(page.at);
    },
    fireCue,
    attach(bridge) {
      frame = bridge;
      if (!bridge || !bridge.ready) return;
      if (waiting) {
        const w = waiting;
        waiting = null;
        bridge.post(w.instant ? { t: 'cue', id: w.id, instant: true } : { t: 'cue', id: w.id });
      } else if (lastFired) {
        // a rebuilt frame (theme, light scope) starts blank: put it back
        // where it was, without animating the way there
        bridge.post({ t: 'cue', id: lastFired, instant: true });
      }
    },
    pending: () => waiting?.id ?? null,
  };
}

function sorted(marks: Mark[]): Mark[] {
  return marks
    .filter((m) => Array.isArray(m) && typeof m[0] === 'number' && typeof m[1] === 'string')
    .map((m, i) => [m, i] as const)
    .sort((a, b) => a[0][0] - b[0][0] || a[1] - b[1])
    .map(([m]) => m);
}

/** The runner this page uses, fed from the live stores. */
export const cueRunner = createCueRunner({
  position: (k) => playoutClock.position(k),
  later: (ms, fn) => { const t = setTimeout(fn, ms); return () => clearTimeout(t); },
});

let wired = false;

/** Feed `cueRunner` from `conversation.speaking`, the playout clock and
 *  `scratchpad.page`. Idempotent; the page frame calls it on mount. */
export function wireCueRunner(): void {
  if (wired) return;
  wired = true;
  wirePlayoutClock();
  type Sp = { text?: string; n?: number; marks?: Mark[] };
  const speaking = (): Sp => (useConversation.getState().data?.speaking ?? {}) as Sp;
  const fromSpeaking = () => {
    const sp = speaking();
    cueRunner.setSentence(sentenceKey(sp), sp.marks);
  };
  const fromPage = () => {
    const pad = useAgents.getState().data?.scratchpad as { page?: PagePosition } | undefined;
    cueRunner.setPage(pad?.page, !!speaking().text);
  };
  fromSpeaking();
  fromPage();
  useConversation.subscribe(() => { fromSpeaking(); fromPage(); });
  useAgents.subscribe(fromPage);
  playoutClock.subscribe(() => cueRunner.check());
}
