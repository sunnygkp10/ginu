/**
 * What a `{{…}}` reference may name from one step's position — the
 * reference picker's own data (`workflowedit`, task 70), built straight
 * from the definition `ext.read` already handed the canvas rather than a
 * second fetch. Mirrors `vori/extensions/workflow_data.py`'s `ROOTS`/
 * `Scope`/`RUN_FIELDS` so the picker only ever offers what the save-time
 * checker (task 57) will actually accept — nobody hand-types `{{steps.…}}`
 * and nobody is offered a reference that would be refused.
 *
 * `workflow_data.Scope` does not order by position — a reference to a step
 * declared later in the file is a save-time pass, not a refusal (only a
 * runtime no-op, since it hasn't run yet) — so this picker offers every
 * step in the definition except the one being edited, not just the ones
 * before it, matching that same leniency rather than inventing a stricter
 * rule the backend doesn't enforce.
 */
import type { WorkflowDefinition, WorkflowStep } from './graph';

export interface RefItem {
  /** what lands in the field, braces included */
  expr: string;
  /** the picker's own label — the step's title/id, or the field's name */
  label: string;
}

export interface RefGroup {
  title: string;
  items: RefItem[];
}

/** `RUN_FIELDS` (`workflow_data.py`) — the closed set `{{run.*}}` may name. */
const RUN_FIELDS = ['id', 'workflow', 'started_at', 'actor', 'def_hash'] as const;

function namedItems(items: unknown, root: string): RefItem[] {
  const list = Array.isArray(items) ? items : [];
  const out: RefItem[] = [];
  for (const item of list) {
    if (item && typeof item === 'object' && typeof (item as { name?: unknown }).name === 'string') {
      const name = (item as { name: string }).name;
      if (name) out.push({ expr: `{{${root}.${name}}}`, label: name });
    }
  }
  return out;
}

/** Every step id in the definition, plus whether `target` sits inside a
 *  loop body and which loop — walked once, recursively, the same shape
 *  `workflow_data._step_ids` walks on the Python side. */
function walkSteps(steps: WorkflowStep[] | undefined, target: string | null | undefined,
                   inLoop: boolean): { ids: { id: string; title: string }[]; targetInLoop: boolean } {
  const ids: { id: string; title: string }[] = [];
  let targetInLoop = false;
  for (const step of steps ?? []) {
    if (!step || typeof step.id !== 'string' || !step.id) continue;
    ids.push({ id: step.id, title: typeof step.title === 'string' && step.title.trim() ? step.title.trim() : step.id });
    if (step.id === target && inLoop) targetInLoop = true;
    if (step.kind === 'loop' && Array.isArray(step.body)) {
      const nested = walkSteps(step.body, target, true);
      ids.push(...nested.ids);
      if (nested.targetInLoop) targetInLoop = true;
    }
  }
  return { ids, targetInLoop };
}

/**
 * Every reference the field belonging to `stepId` may use — `null` for a
 * definition-level field (an input's own `default`, say), which still
 * gets `input`/`vars`/`out`/`steps`/`run`, just never `loop`/`trigger`
 * unless the definition itself declares a trigger.
 */
export function availableReferences(
  def: WorkflowDefinition | null | undefined, stepId: string | null,
): RefGroup[] {
  const groups: RefGroup[] = [];

  const inputs = namedItems(def?.inputs, 'input');
  if (inputs.length) groups.push({ title: 'inputs', items: inputs });

  const vars = namedItems(def?.vars, 'vars');
  if (vars.length) groups.push({ title: 'vars', items: vars });

  const outputs = namedItems(def?.outputs, 'out');
  if (outputs.length) groups.push({ title: 'outputs', items: outputs });

  const { ids, targetInLoop } = walkSteps(def?.steps, stepId, false);
  const stepItems = ids
    .filter((s) => s.id !== stepId)
    .flatMap((s): RefItem[] => [
      { expr: `{{steps.${s.id}.text}}`, label: `${s.title} — text` },
      { expr: `{{steps.${s.id}.json}}`, label: `${s.title} — structured` },
    ]);
  if (stepItems.length) groups.push({ title: 'steps', items: stepItems });

  if (targetInLoop) {
    groups.push({ title: 'loop', items: [{ expr: '{{loop.item}}', label: 'the current item' }] });
  }

  // `{{trigger.<field>}}` needs a field name the picker cannot know in
  // advance — the payload's shape depends on what actually fired — so
  // there is no group here to click; a person names the field by hand,
  // the same way they would say it aloud. `def?.trigger` gates nothing
  // clickable, so it is not read here.

  groups.push({
    title: 'run',
    items: RUN_FIELDS.map((f) => ({ expr: `{{run.${f}}}`, label: f })),
  });

  return groups;
}
