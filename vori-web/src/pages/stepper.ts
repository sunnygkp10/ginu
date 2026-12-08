/**
 * Stepper state (htmlpad design 15.2, task S.2): pure functions over a
 * page manifest's anchors. No React, no store. A step is 1-based on the
 * wire (`anchors[].step`, `steps`); a position here is a 0-based index
 * into `stepAnchors`, which is what a row in the step list and the
 * `page.step` act both count in.
 */

/** The part of a manifest the stepper reads (`vori/pages/check.py`). */
export interface ManifestAnchor { id: string; label: string; step: number }
export interface StepManifest { anchors?: ManifestAnchor[] | null; steps?: number }

/** The first anchor of each step, in step order. A step with no anchor of
 *  its own (the validator never makes one) is skipped, so the list is
 *  always dense. */
export function stepAnchors(manifest: StepManifest | null | undefined): string[] {
  const seen = new Map<number, string>();
  for (const a of manifest?.anchors ?? []) {
    if (!a || typeof a.id !== 'string' || !Number.isFinite(a.step)) continue;
    if (!seen.has(a.step)) seen.set(a.step, a.id);
  }
  return [...seen.entries()].sort((x, y) => x[0] - y[0]).map(([, id]) => id);
}

/** Labels for the same steps, parallel to `stepAnchors`: the label of the
 *  anchor that opens each step. */
export function stepLabels(manifest: StepManifest | null | undefined): string[] {
  const first = new Set(stepAnchors(manifest));
  return (manifest?.anchors ?? []).filter((a) => first.has(a.id)).map((a) => a.label);
}

/** Keep an index inside `[0, count - 1]`; an empty list clamps to 0. */
export function clamp(index: number, count: number): number {
  if (!Number.isFinite(index) || count <= 0) return 0;
  return Math.min(Math.max(Math.trunc(index), 0), count - 1);
}

/** The step after `index`; at the last step, the same step. */
export function next(index: number, count: number): number {
  return clamp(index + 1, count);
}

/** The step before `index`; at the first step, the same step. */
export function prev(index: number, count: number): number {
  return clamp(index - 1, count);
}

/** Which step an anchor belongs to, as an index into `stepAnchors` (a
 *  nested anchor takes its step's index), or -1 if the manifest does not
 *  know the id. */
export function stepOf(manifest: StepManifest | null | undefined, anchorId: string): number {
  const a = (manifest?.anchors ?? []).find((x) => x.id === anchorId);
  if (!a) return -1;
  const steps = [...new Set((manifest?.anchors ?? []).map((x) => x.step))].sort((x, y) => x - y);
  return steps.indexOf(a.step);
}
