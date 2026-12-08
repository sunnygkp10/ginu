/**
 * Guided tours as data. A tour carries
 * no prose of its own: every spoken or shown word is read from somewhere
 * already lint-checked — the info-panel content for `from: 'info'`, the
 * release's own CHANGELOG bullet for `from: 'changelog'`. There is
 * deliberately no `say:` field; a lead that reads badly aloud is fixed in
 * the info panel, both copies, in one commit.
 *
 * Deliberately a leaf: nothing here imports a screen.
 */

import type { InfoSurface } from '../infopanel/content';

export type TourKind = 'first-run' | 'whats-new';

/** What vori does once a step's lead has been said (decision 3, amended).
 * Data, not speech: the server turns it into an instruction
 *  for the brain, which says it in its own words.
 *  - `questions` — invite questions, then offer to move on
 *  - `continue`  — offer to move on without inviting questions first */
export type StepAsk = 'questions' | 'continue';

export type StepTarget = { surface: InfoSurface } | { anchor: string };

export type StepCopy =
  | { from: 'info' }
  | { from: 'changelog'; text: string };

export interface Step {
  id: string;
  /** What lights up. `surface` is an InfoSurface key; `anchor` names a
   *  `data-tour` attribute for a visual change with no info panel. */
  target: StepTarget;
  /** Where the words come from. Exactly one source. */
  copy: StepCopy;
  /** Default `questions`. */
  ask?: StepAsk;
  /** Phone behaviour (§4): `skip` drops the step on a phone; an anchor
   *  points it at a different element there. Default: same as desktop. */
  phone?: 'skip' | { anchor: string };
  /** Where an `anchor` target lives. Surfaces carry their own route in
   *  `surfaces.ts`; an anchor has none of its own. */
  route?: string;
}

export interface Tour {
  id: string;
  kind: TourKind;
  /** Card header. Chrome, not narration — it is never spoken. */
  title: string;
  steps: Step[];
  /** Shown after the last step when a what's-new tour was capped. */
  more?: { label: string; route: string };
}

/** One step with every word resolved — what the engine renders and what
 *  the server is told to speak. */
export interface ResolvedStep {
  id: string;
  /** `data-tour` value the overlay rings. */
  target: string;
  /** Route to be on before ringing; '' means "wherever we are". */
  route: string;
  /** Short name — the card title and the "move on to …" in vori's offer. */
  title: string;
  /** The spoken line, markdown stripped. Said verbatim, never paraphrased. */
  lead: string;
  /** The surface whose full info panel "More" opens, if any. */
  info: InfoSurface | null;
  /** That panel's full text — context for the brain, never spoken. */
  infoMarkdown?: string;
  ask: StepAsk;
}

export interface ResolvedTour {
  id: string;
  kind: TourKind;
  title: string;
  steps: ResolvedStep[];
  more?: { label: string; route: string };
  /** Steps dropped while resolving, with why — logged, never fatal. */
  skipped: { id: string; why: string }[];
}
