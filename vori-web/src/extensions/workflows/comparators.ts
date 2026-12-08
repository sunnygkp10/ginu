/**
 * The closed comparator set (`workflowedit`, task 70) — read-only mirror of
 * `vori/extensions/comparators.py::NAMES`/`UNARY`, the one vocabulary a
 * surface's `{% if %}` and a workflow's `branch` step both answer to. This
 * file holds no evaluator — the canvas never evaluates a condition, it only
 * offers the closed list of ten as a `<select>` for a case's `op` — so
 * there is nothing here for the two to drift on beyond this literal list,
 * copied by hand because the frontend has no import path into the Python
 * module the backend already treats as the one source of truth.
 */

export const COMPARATOR_NAMES = [
  'is', 'is not', 'contains', 'matches',
  'is empty', 'is not empty', '>', '<', '>=', '<=',
] as const;

export type ComparatorName = (typeof COMPARATOR_NAMES)[number];

/** The two that take a left-hand side only — no `right` field makes sense
 *  for these, the same rule `workflow_data._check_ref`/`check_condition`
 *  enforces at save time. */
export const UNARY_COMPARATORS: ReadonlySet<string> = new Set(['is empty', 'is not empty']);
