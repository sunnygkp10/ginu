/**
 * The tour engine (guided-tours design §2): a small state machine in a
 * zustand store, like store/overlays.ts.
 * The CLIENT owns the step. Next, Back, Skip and Finish apply here at once
 * and are reported after — on a phone the round trip is ~500 ms and a
 * button that waits for the Mac feels broken. The SERVER owns start and
 * end: a tour runs only once `session.tour` says so, which only `/tour`
 * can make true — so a tour is only ever one the user asked for (ADR 0038).
 *
 * Effects reach the network through `configureTourIO`, set once by the
 * overlay, so this file stays a leaf and the tests can watch every send.
 */

import { create } from 'zustand';
import type { TourSlot } from 'vori-types';
import { findTour } from './registry';
import { resolveTour } from './resolve';
import type { ResolvedStep, ResolvedTour } from './types';

export interface TourIO {
  /** `/tour <arg>` through the browser's command door */
  command: (arg: string) => void;
  /** the step this client just rendered (`tour_step` act) */
  report: (p: {
    nonce: string; step: number; total: number; title: string; lead: string;
    next_title?: string; titles?: string[]; info?: string; ask?: string;
  }) => void;
}

let io: TourIO = { command: () => {}, report: () => {} };
export function configureTourIO(next: TourIO): void { io = next; }

export interface TourRun {
  tour: ResolvedTour;
  index: number;
  nonce: string;
  /** the server seq this run last adopted */
  seq: number;
}

interface TourState {
  run: TourRun | null;
  /** runs this client ended itself: a late slot echo of one of them must
   *  never bring it back (never resumes by itself) */
  ended: string[];
  /** the slot as last received, for the entry points (seen, offer) */
  slot: TourSlot | null;
  adopt: (slot: TourSlot | undefined, ctx: { phone: boolean; current?: string }) => void;
  next: () => void;
  back: () => void;
  skip: () => void;
  finish: () => void;
  /** the current target never mounted: move on without a word to anyone */
  passMissing: () => void;
}

export function currentStep(run: TourRun | null): ResolvedStep | null {
  return run ? run.tour.steps[run.index] ?? null : null;
}

const remember = (ended: string[], nonce: string) => [...ended.slice(-19), nonce];

export const useTour = create<TourState>((set, get) => ({
  run: null,
  ended: [],
  slot: null,

  adopt: (slot, { phone, current }) => {
    if (!slot) return;
    const { run, ended } = get();
    set({ slot });
    if (!slot.active || !slot.id || !slot.nonce) {
      if (run) set({ run: null });
      return;
    }
    if (ended.includes(slot.nonce)) return;
    const seq = slot.seq ?? 0;
    if (run && run.nonce === slot.nonce) {
      if (seq <= run.seq) return;
      const index = Math.max(0, Math.min(slot.step ?? 0, run.tour.steps.length - 1));
      if (index === run.index) { set({ run: { ...run, seq } }); return; }
      set({ run: { ...run, index, seq } });
      return;
    }
    const def = findTour(slot.id, { seen: slot.seen, current });
    if (!def) {
      console.info(`[tour] unknown tour ${slot.id}; ending it`);
      io.command('end');
      return;
    }
    const tour = resolveTour(def, { phone });
    for (const s of tour.skipped) console.info(`[tour] ${tour.id}: skipped step ${s.id} — ${s.why}`);
    if (!tour.steps.length) {
      // What's-new with nothing tagged since the user last looked, or a tour
      // whose every stop is missing on this device: the server is told
      // it was EMPTY, so vori says so plainly instead of narrating air.
      console.info(`[tour] ${tour.id}: nothing to show here; ending it`);
      set({ ended: remember(get().ended, slot.nonce) });
      io.command('end empty');
      return;
    }
    const index = Math.max(0, Math.min(slot.step ?? 0, tour.steps.length - 1));
    set({ run: { tour, index, nonce: slot.nonce, seq } });
  },

  next: () => {
    const { run } = get();
    if (!run) return;
    const to = run.index + 1;
    if (to >= run.tour.steps.length) {
      set({ run: null, ended: remember(get().ended, run.nonce) });
      io.command('end completed');
      return;
    }
    set({ run: { ...run, index: to } });
    io.command(`goto ${to}`);
  },

  back: () => {
    const { run } = get();
    if (!run || run.index === 0) return;
    const to = run.index - 1;
    set({ run: { ...run, index: to } });
    io.command(`goto ${to}`);
  },

  skip: () => {
    const { run } = get();
    if (!run) return;
    const to = run.index + 1;
    if (to >= run.tour.steps.length) {
      set({ run: null, ended: remember(get().ended, run.nonce) });
      io.command('end completed');
      return;
    }
    set({ run: { ...run, index: to } });
    io.command(`skip ${to}`);
  },

  finish: () => {
    const { run } = get();
    if (!run) return;
    // Local first: the card is gone the instant it is pressed, and the
    // server cuts the speech on the same message.
    set({ run: null, ended: remember(get().ended, run.nonce) });
    io.command('end');
  },

  passMissing: () => {
    const { run } = get();
    if (!run) return;
    const step = currentStep(run);
    console.info(`[tour] ${run.tour.id}: ${step?.id ?? '?'} is not on screen here; moving on`);
    const steps = run.tour.steps.filter((_, i) => i !== run.index);
    if (!steps.length) {
      set({ run: null, ended: remember(get().ended, run.nonce) });
      io.command('end completed');
      return;
    }
    const index = Math.min(run.index, steps.length - 1);
    set({ run: { ...run, tour: { ...run.tour, steps }, index } });
    io.command(`goto ${index}`);
  },
}));

/** Tell the server what is on screen now. Called by the overlay once the
 *  step has actually rendered, never by the buttons — a step that was
 *  passed over never speaks. */
export function reportStep(run: TourRun): void {
  const step = currentStep(run);
  if (!step) return;
  const next = run.tour.steps[run.index + 1];
  io.report({
    nonce: run.nonce,
    step: run.index,
    total: run.tour.steps.length,
    title: step.title,
    lead: step.lead,
    next_title: next?.title,
    titles: run.tour.steps.map((x) => x.title),
    info: step.infoMarkdown,
    ask: step.ask,
  });
}
