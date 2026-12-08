/**
 * The workflow definition as the canvas reads it (`workflowcanvas`, task
 * 69) — the shapes `ext.read` returns for `kind: "workflow"`, plus the
 * pure functions that turn one step into the words and the edges a reader
 * sees. No geometry here; that is `layout.ts`.
 *
 * Everything is written against `vori/extensions/workflow_validate.py`'s
 * own tables (the ten kinds, the common envelope, `_REF_FIELDS`) rather
 * than a second guess at them, and every field is optional on the way in:
 * a definition mid-interview is a normal state (§3.5.5, and the validator
 * refuses nothing while a workflow is off), so this page has to draw a
 * half-written graph without throwing. Anything missing reads as missing.
 */

/** The ten kinds (`workflow_validate.STEP_KINDS`, WF-11, closed). Widened
 *  with `(string & {})` so an unknown kind arriving from a newer backend
 *  renders as itself instead of crashing the page — the frontend tolerates
 *  an older/newer Python either way. */
export type StepKind =
  | 'agent' | 'skill' | 'checkpoint' | 'branch' | 'loop'
  | 'call' | 'subflow' | 'notify' | 'wait' | 'stop'
  | (string & {});

/** One `{left, op, right}` condition — `workflow_steps_control._validate_when`,
 *  over `comparators.NAMES`'s closed set. */
export interface StepCondition {
  left?: unknown;
  op?: string;
  right?: unknown;
}

export interface BranchCase {
  when?: StepCondition;
  next?: string;
}

export interface WorkflowStep {
  id: string;
  kind: StepKind;
  title?: string;
  /** a step id, or several to fan out in parallel */
  next?: string | string[];
  retry?: { attempts?: number; backoff_s?: number };
  timeout_s?: number;
  /** the route itself, or `{route, step}` when it routes to a step */
  on_error?: string | { route?: string; step?: string };
  on_error_step?: string;
  set?: Record<string, unknown>;
  append?: Record<string, unknown>;
  arms?: string[];
  // kind-specific, all optional — see the per-kind tables in
  // workflow_validate._REQUIRED_FIELDS
  cases?: BranchCase[];
  else?: string;
  options?: unknown[];
  outputs?: Record<string, string>;
  body?: WorkflowStep[];
  over?: unknown;
  [field: string]: unknown;
}

export interface WorkflowInput {
  name?: string;
  description?: string;
  type?: string;
  required?: boolean;
  default?: unknown;
  ask?: string;
}

export interface WorkflowDefinition {
  slug?: string;
  name?: string;
  use_when?: string;
  description?: string;
  enabled?: boolean;
  start?: string;
  steps?: WorkflowStep[];
  inputs?: WorkflowInput[];
  outputs?: WorkflowInput[];
  vars?: WorkflowInput[];
  settings?: Record<string, unknown>;
  trigger?: unknown;
  [field: string]: unknown;
}

/** The envelope keys every kind shares (`workflow_validate`'s "common step
 *  envelope"), plus the two the canvas draws as edges rather than fields.
 *  The inspector's parameter list is "everything else", so this is the one
 *  place that list is decided. */
export const ENVELOPE_FIELDS: ReadonlySet<string> = new Set([
  'id', 'kind', 'title', 'next', 'retry', 'timeout_s', 'on_error',
  'on_error_step', 'set', 'append', 'arms',
  // drawn on the canvas, never as a parameter row
  'cases', 'else', 'outputs', 'body',
]);

export type EdgeKind = 'next' | 'case' | 'else' | 'option' | 'error';

export interface OutEdge {
  to: string;
  kind: EdgeKind;
  /** the words on the edge — a case's condition, a checkpoint option, or
   *  nothing at all for the ordinary next */
  label?: string;
}

function text(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  return JSON.stringify(value);
}

/**
 * A `{{…}}` reference, short enough to read on an edge:
 * `{{steps.triage.json.severity}}` becomes `triage.severity`. The parts
 * dropped are the ones that say where a value came from rather than which
 * value it is — the `steps.` prefix, and the `.text`/`.json` form selector
 * — because on an edge the step and the field are what identify it, and a
 * label truncated mid-`{{steps.` identifies nothing at all. The inspector
 * shows the reference in full; this is the glance version.
 */
export function shortRef(value: unknown): string {
  const raw = text(value);
  const match = /^\{\{\s*(.+?)\s*\}\}$/.exec(raw);
  if (!match) return raw;
  const parts = match[1].split('.').filter((p) => p !== 'json' && p !== 'text');
  if (parts[0] === 'steps') parts.shift();
  return parts.join('.') || match[1];
}

/** One condition in the words the comparator set already speaks
 *  (`comparators.NAMES`) — "`{{steps.triage.json.severity}}` is high". The
 *  two unary comparators take no right-hand side, so naming one would be a
 *  lie about the condition. `short` shortens each side through `shortRef`,
 *  which is what an edge label uses. */
export function whenSummary(when: StepCondition | undefined | null,
                            opts: { short?: boolean } = {}): string {
  if (!when || !when.op) return '';
  const form = opts.short ? shortRef : text;
  const left = form(when.left);
  const unary = when.op === 'is empty' || when.op === 'is not empty';
  if (unary) return `${left} ${when.op}`.trim();
  const right = form(when.right);
  return `${left} ${when.op} ${right}`.trim();
}

/** `on_error` in its two written forms — the route alone, or `{route, step}`
 *  (`workflow_validate._error_route`, kept identical on purpose). */
export function errorRoute(step: WorkflowStep): { route: string; target: string } {
  const raw = step.on_error;
  if (raw && typeof raw === 'object') {
    return { route: text(raw.route), target: text(raw.step) };
  }
  return { route: text(raw), target: text(step.on_error_step) };
}

/** Every edge leaving one step, in the order a reader meets them: a
 *  branch's cases then its `else`, a checkpoint's outputs then its `next`,
 *  otherwise just `next` — and the error route last, because it is not the
 *  normal path.
 *
 *  A `stop` has none by definition, which is what makes "the trigger goes
 *  silent" drawable rather than merely true. */
export function outgoingEdges(step: WorkflowStep): OutEdge[] {
  const edges: OutEdge[] = [];
  const pushNext = () => {
    const nxt = step.next;
    if (typeof nxt === 'string' && nxt) edges.push({ to: nxt, kind: 'next' });
    else if (Array.isArray(nxt)) {
      for (const t of nxt) if (typeof t === 'string' && t) edges.push({ to: t, kind: 'next' });
    }
  };

  if (step.kind === 'branch') {
    for (const c of step.cases ?? []) {
      if (c && typeof c.next === 'string' && c.next) {
        edges.push({ to: c.next, kind: 'case', label: whenSummary(c.when, { short: true }) || 'when' });
      }
    }
    if (typeof step.else === 'string' && step.else) {
      edges.push({ to: step.else, kind: 'else', label: 'otherwise' });
    }
  } else if (step.kind === 'checkpoint') {
    for (const [option, target] of Object.entries(step.outputs ?? {})) {
      if (typeof target === 'string' && target) {
        edges.push({ to: target, kind: 'option', label: String(option) });
      }
    }
    pushNext();
  } else if (step.kind !== 'stop') {
    pushNext();
  }

  const { route, target } = errorRoute(step);
  if (route === 'step' && target) edges.push({ to: target, kind: 'error', label: 'on error' });
  return edges;
}

/** The line a node leads with. A `title` is a person's own words for this
 *  step and always wins; without one, each kind says the thing it is
 *  actually going to do, using its own required field (§3.5.2) rather than
 *  repeating the kind word — the kind is already shown beside it. */
export function stepLabel(step: WorkflowStep): string {
  if (typeof step.title === 'string' && step.title.trim()) return step.title.trim();
  switch (step.kind) {
    case 'agent': return text(step.agent) || 'an agent';
    case 'skill': return text(step.skill) || 'a skill';
    case 'checkpoint': return text(step.ask) || 'ask me';
    case 'branch': return 'branch';
    case 'loop': return `for each ${shortRef(step.over)}`.trim();
    case 'call': return text(step.integration) || 'a call';
    case 'subflow': return text(step.workflow) || 'another workflow';
    case 'notify': return text(step.message) || 'notify';
    case 'wait': return `wait for ${text(step.for)}`.trim();
    case 'stop': return text(step.status) ? `stop — ${text(step.status)}` : 'stop';
    default: return step.id;
  }
}

/** `stepLabel`, plus the step's own id when there is no explicit title —
 *  for a picker's list rather than the canvas. Two steps that fall back to
 *  the same field (two `agent` steps naming the same agent, say) render
 *  the same `stepLabel`; the canvas tells them apart by position, but a
 *  dropdown has nothing else to go on, so the id is folded in here instead
 *  of into `stepLabel` itself, which the canvas still renders bare. */
export function pickerLabel(step: WorkflowStep): string {
  if (typeof step.title === 'string' && step.title.trim()) return step.title.trim();
  return `${stepLabel(step)} (${step.id})`;
}

/**
 * Every OTHER step id `stepId` may point at — `next`, a branch case, a
 * checkpoint output, an error hand-off (`workflowedit`, task 70). Scope-
 * local, not workflow-wide: `workflow_validate._collect_scope` builds one
 * `_Scope` per `steps` list — the workflow's own top level, or one loop's
 * `body` — and `_check_edge` only ever resolves a target inside the SAME
 * scope, because a loop **contains** its body rather than wiring a
 * back-edge (§3.5.2 kind 5) — a step outside cannot jump in and a body
 * step cannot jump out. This is the edge picker's own scope; a `{{…}}`
 * data reference is a different question with a workflow-wide answer
 * (`referenceScope.availableReferences`), because data flows out of a
 * scope even though control never does.
 */
export function siblingSteps(
  def: WorkflowDefinition | null | undefined, stepId: string | null,
): { id: string; title: string }[] {
  const scopeContaining = (steps: WorkflowStep[] | undefined): WorkflowStep[] | null => {
    for (const step of steps ?? []) {
      if (!step || typeof step.id !== 'string') continue;
      if (step.id === stepId) return steps ?? null;
      if (step.kind === 'loop' && Array.isArray(step.body)) {
        const found = scopeContaining(step.body);
        if (found) return found;
      }
    }
    return null;
  };
  const scope = scopeContaining(Array.isArray(def?.steps) ? (def!.steps as WorkflowStep[]) : []);
  if (!scope) return [];
  return scope
    .filter((s) => s && typeof s.id === 'string' && s.id !== stepId)
    .map((s) => ({ id: s.id, title: pickerLabel(s) }));
}

/** The second line, when the kind has one more fact worth carrying at a
 *  glance. Empty rather than padded out: a node with nothing more to say
 *  should be shorter, not filled. */
export function stepDetail(step: WorkflowStep): string {
  switch (step.kind) {
    case 'agent': return text(step.prompt);
    case 'branch': return `${(step.cases ?? []).length} case${(step.cases ?? []).length === 1 ? '' : 's'}, then otherwise`;
    case 'loop': return `${(step.body ?? []).length} step${(step.body ?? []).length === 1 ? '' : 's'} per item`;
    case 'call': return text(step.run);
    case 'checkpoint': return (step.options ?? []).map((o) => text(o)).join(' · ');
    case 'notify': return text(step.channel);
    case 'stop': return text(step.message);
    default: return '';
  }
}
