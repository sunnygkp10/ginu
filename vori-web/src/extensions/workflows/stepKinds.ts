/**
 * The ten step kinds (`workflowedit`, task 70) — a literal mirror of
 * `vori/extensions/workflow_validate.STEP_KINDS` (WF-11, closed: a
 * workflow may contain nothing else). The only place the "add a step"
 * form needs the closed set as a `<select>`'s own options; every other
 * file reads `graph.StepKind`, which stays widened with `(string & {})`
 * so an unknown kind arriving from a newer backend still renders.
 */
export const STEP_KINDS = [
  'agent', 'skill', 'checkpoint', 'branch', 'loop',
  'call', 'subflow', 'notify', 'wait', 'stop',
] as const;

export type NewStepKind = (typeof STEP_KINDS)[number];
