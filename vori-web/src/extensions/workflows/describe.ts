/**
 * What a step does, in sentences, and the numbered outline of a whole
 * workflow (workflow redesign plan §4.4, task X2). Pure functions of the
 * definition: no model call, no DOM, nothing stored. The side panel reads
 * these first and shows the editable fields second, because the panel is
 * read far more often than it is edited.
 *
 * Every field is optional on the way in. A definition mid-interview is a
 * normal state, so a missing field reads as missing ("an agent", "no
 * brief") rather than throwing.
 */
import {
  errorRoute, outgoingEdges, shortRef, stepLabel, whenSummary,
  type WorkflowDefinition, type WorkflowStep,
} from './graph';

function text(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  return JSON.stringify(value);
}

function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? '' : 's'}`;
}

/** The scope (top level, or one loop's body) that holds `stepId`. */
function scopeOf(def: WorkflowDefinition | null | undefined, stepId: string): WorkflowStep[] {
  const search = (steps: WorkflowStep[] | undefined): WorkflowStep[] | null => {
    for (const step of steps ?? []) {
      if (!step || typeof step.id !== 'string') continue;
      if (step.id === stepId) return steps ?? null;
      if (step.kind === 'loop' && Array.isArray(step.body)) {
        const found = search(step.body);
        if (found) return found;
      }
    }
    return null;
  };
  return search(Array.isArray(def?.steps) ? (def?.steps as WorkflowStep[]) : []) ?? [];
}

/** "Verify phase 2 (step 6)" — a step by name and by position. */
function targetName(scope: WorkflowStep[], id: string): string {
  const at = scope.findIndex((s) => s?.id === id);
  if (at < 0) return id;
  return `${stepLabel(scope[at])} (step ${at + 1})`;
}

/** The shorter form the outline uses: just the position, or the id when
 *  the target is not in this scope. */
function targetNumber(scope: WorkflowStep[], id: string): string {
  const at = scope.findIndex((s) => s?.id === id);
  return at < 0 ? id : String(at + 1);
}

/** "agent · verify", the small tag beside a step's name. */
export function kindLine(step: WorkflowStep): string {
  switch (step.kind) {
    case 'agent': return text(step.agent) ? `agent · ${text(step.agent)}` : 'agent';
    case 'skill': return text(step.skill) ? `skill · ${text(step.skill)}` : 'skill';
    default: return text(step.kind);
  }
}

// ── parallel steps (plan §5.2) ──────────────────────────────────────────

/** Step ids reachable from `from` over ordinary edges, nearest first. */
function reachable(byId: Map<string, WorkflowStep>, from: string): string[] {
  const seen: string[] = [];
  const queue = [from];
  while (queue.length) {
    const id = queue.shift() as string;
    if (seen.includes(id)) continue;
    seen.push(id);
    const step = byId.get(id);
    if (step) for (const e of outgoingEdges(step)) if (e.kind !== 'error') queue.push(e.to);
  }
  return seen;
}

/** A fan-out's branches (its `next` list) and the join: the first step all
 *  of them reach, which is where the validator requires them to meet. */
export function fanOut(step: WorkflowStep, scope: WorkflowStep[]):
  { branches: string[]; join: string | null } | null {
  const branches = Array.isArray(step.next) ? step.next.filter((t) => typeof t === 'string' && t) : [];
  if (branches.length < 2) return null;
  const byId = new Map(scope.filter((s) => s && s.id).map((s) => [s.id, s]));
  const reach = branches.map((b) => reachable(byId, b));
  const join = reach[0].find((id) => reach.every((r, i) => i === 0 || r.includes(id))) ?? null;
  return { branches, join };
}

/** Every fan-out in the scope whose join is `stepId`: how many branches
 *  arrive there, or 0 when the step is not a join. */
function joinArity(scope: WorkflowStep[], stepId: string): number {
  let n = 0;
  for (const s of scope) {
    const f = s ? fanOut(s, scope) : null;
    if (f && f.join === stepId) n += f.branches.length;
  }
  return n;
}

/** The extra sentences a step earns from the parallel fields: it starts
 *  branches, it is where they meet, it holds a lock, it fails its branch. */
export function parallelNotes(step: WorkflowStep, scope: WorkflowStep[],
                              def?: WorkflowDefinition | null): string[] {
  const notes: string[] = [];
  const fan = fanOut(step, scope);
  if (fan) {
    const names = fan.branches.map((b) => targetName(scope, b)).join(', ');
    const meet = fan.join ? `They meet at ${targetName(scope, fan.join)}.` : 'They do not meet at one step yet.';
    const cancel = text(step.on_branch_error) === 'cancel_others';
    const max = Number((def?.settings as { parallel_max?: unknown } | undefined)?.parallel_max) || 3;
    notes.push(
      `Then starts ${fan.branches.length} branches side by side: ${names}. ${meet} The run goes on only `
      + `when every branch has passed. If one fails, the others ${cancel ? 'are stopped' : 'finish first'}, `
      + 'then the run ends as failed at the join.'
      + (fan.branches.length > max ? ` At most ${max} run at once; the rest wait their turn.` : ''));
  }
  const arrive = joinArity(scope, step.id);
  if (arrive > 0) {
    notes.push(`Where ${arrive} side-by-side branches meet. It starts only when every branch has passed; `
      + 'if one failed, the run stops before it.');
  }
  const lock = text(step.lock).trim();
  if (lock) {
    notes.push(`Holds the ${lock} lock while it runs. If another branch or run has it, this step waits its turn.`);
  }
  if (step.fail === true) {
    notes.push('When it finishes, its branch is marked failed, with this step\'s text as the reason, '
      + 'and the join ends the run as failed.');
  }
  return notes;
}

/** The "What it does" sentence for one step, by kind (plan §4.4 table). */
export function whatItDoes(step: WorkflowStep, scope: WorkflowStep[] = []): string {
  switch (step.kind) {
    case 'agent': {
      const who = text(step.agent) ? `the ${text(step.agent)} agent` : 'an agent';
      if (step.mode === 'inline') return `Sends ${who} this brief, with no tools, inline.`;
      const project = text(step.project);
      return project
        ? `Sends ${who} this brief, in the ${project} repo.`
        : `Sends ${who} this brief, with a worker.`;
    }
    case 'skill':
      return `Runs the ${text(step.skill) || 'chosen'} skill with a worker.`;
    case 'branch': {
      const cases = (step.cases ?? []).map((c) => {
        const to = c?.next ? targetName(scope, c.next) : 'nowhere';
        return `if ${whenSummary(c?.when) || 'a condition'} → ${to}`;
      });
      const otherwise = typeof step.else === 'string' && step.else
        ? `otherwise → ${targetName(scope, step.else)}` : 'otherwise nothing more';
      return `Chooses: ${[...cases, otherwise].join('; ')}.`;
    }
    case 'loop': {
      const n = Array.isArray(step.body) ? step.body.length : 0;
      const over = shortRef(step.over) || 'its items';
      const parallel = step.mode === 'parallel';
      const k = Number(step.parallel_max);
      const how = parallel && k > 1 ? `up to ${k} at once` : 'one at a time';
      return `Repeats its ${plural(n, 'inner step')} for each item of ${over}, ${how}.`;
    }
    case 'checkpoint': {
      const options = (Array.isArray(step.options) ? step.options : []).map(text).filter(Boolean);
      const ask = `Stops and asks you: “${text(step.ask)}”`;
      return options.length ? `${ask}, offering ${options.join(', ')}.` : `${ask}.`;
    }
    case 'call':
      return text(step.integration)
        ? `Runs the command \`${text(step.run)}\` (checks the ${text(step.integration)} integration first).`
        : `Runs the command \`${text(step.run)}\`.`;
    case 'subflow':
      return `Runs the workflow ${text(step.workflow) || '(none chosen)'} and waits for it.`;
    case 'notify':
      return `Tells you: “${text(step.message)}”`;
    case 'wait': {
      const trigger = text(step.trigger);
      if (trigger && !text(step.for)) return `Waits until ${trigger} fires.`;
      return `Waits ${text(step.for) || 'for a while'}${trigger ? `, or until ${trigger} fires` : ''}.`;
    }
    case 'stop': {
      const status = text(step.status) || 'done';
      return `Ends the run as ${status}.`;
    }
    default:
      return `A ${text(step.kind) || 'step'} step.`;
  }
}

/** What happens when this step fails, in words. */
export function ifItFails(step: WorkflowStep, scope: WorkflowStep[] = [],
                          def?: WorkflowDefinition | null): string {
  const retry = step.retry?.attempts && step.retry.attempts > 1
    ? `Tries up to ${step.retry.attempts} times. ` : 'No retries. ';
  const { route, target } = errorRoute(step);
  let effective = route;
  if (!effective || effective === 'workflow') {
    const settings = (def?.settings ?? {}) as { on_error?: { route?: string } };
    effective = settings.on_error?.route ?? 'stop';
  }
  switch (effective) {
    case 'continue': return `${retry}Carries on to the next step.`;
    case 'step':
      return `${retry}Goes to ${target ? targetName(scope, target) : 'the chosen step'}.`;
    case 'notify-and-stop': return `${retry}Tells you and stops the run.`;
    default: return `${retry}Stops the run.`;
  }
}

export interface ThenEdge { kind: string; label: string; to: string; target: string }

export interface StepDescription {
  id: string;
  /** 1-based position in its scope, and the scope's length */
  index: number;
  total: number;
  /** the author's `phase` label, when the step has one */
  phase: string | null;
  title: string;
  kindLine: string;
  what: string;
  /** the full brief for an agent step, so the panel can offer "show all" */
  brief: string;
  /** how the step's answer is read back, when it asks for a structured one */
  answer: string;
  /** sentences for a fan-out, a join, a `lock` and `fail` — see `parallelNotes` */
  notes: string[];
  then: ThenEdge[];
  ifItFails: string;
}

export function describeStep(step: WorkflowStep,
                             def: WorkflowDefinition | null | undefined): StepDescription {
  const scope = scopeOf(def, step.id);
  const at = scope.findIndex((s) => s?.id === step.id);
  const edges = outgoingEdges(step).filter((e) => e.kind !== 'error');
  const brief = step.kind === 'agent' ? text(step.prompt) : '';
  let what = whatItDoes(step, scope);
  if (step.kind === 'agent' && brief) what = `${what.replace(/\.$/, '')}:`;
  return {
    id: step.id,
    index: at < 0 ? 0 : at + 1,
    total: scope.length,
    phase: text(step.phase).trim() || null,
    title: stepLabel(step),
    kindLine: kindLine(step),
    what,
    brief,
    answer: step.kind === 'agent' && step.output
      ? 'Asks for a structured answer it can route on.' : '',
    notes: parallelNotes(step, scope, def),
    then: edges.map((e) => ({
      kind: e.kind,
      label: e.kind === 'case' ? `If ${e.label ?? ''}`.trim()
        : e.kind === 'else' ? 'Otherwise'
        : e.kind === 'option' ? `If you choose ${e.label ?? ''}`.trim() : 'Then',
      to: e.to,
      target: targetName(scope, e.to),
    })),
    ifItFails: ifItFails(step, scope, def),
  };
}

// ── the outline ──────────────────────────────────────────────────────────

export interface OutlineRow {
  /** 1-based position among the workflow's own steps */
  n: number;
  id: string;
  title: string;
  /** the short second column: "standard agent, in catalogue-panel-site" */
  summary: string;
}

export interface OutlineSection {
  /** the `phase` label shared by this run of steps; null when unlabelled */
  phase: string | null;
  rows: OutlineRow[];
}

function rowSummary(step: WorkflowStep, scope: WorkflowStep[]): string {
  switch (step.kind) {
    case 'agent': {
      const who = text(step.agent) ? `${text(step.agent)} agent` : 'agent';
      if (step.mode === 'inline') return `${who}, inline`;
      const project = text(step.project);
      const answer = step.output ? ' → answer' : '';
      return `${who}${project ? `, in ${project}` : ''}${answer}`;
    }
    case 'branch': {
      const parts = (step.cases ?? []).map((c) => (c?.next ? `→ ${targetNumber(scope, c.next)}` : ''))
        .filter(Boolean);
      if (typeof step.else === 'string' && step.else) {
        parts.push(`otherwise → ${targetNumber(scope, step.else)}`);
      }
      return parts.join(', ');
    }
    case 'loop': return `repeats ${plural(Array.isArray(step.body) ? step.body.length : 0, 'step')}`;
    case 'stop': return `ends ${text(step.status) || 'done'}`;
    default: {
      const fan = fanOut(step, scope);
      return fan ? `${kindLine(step)}, ${fan.branches.length} branches at once` : kindLine(step);
    }
  }
}

/**
 * The numbered outline: consecutive steps sharing a `phase` form a section;
 * steps with no phase form one unlabelled section. List order, not
 * execution order — the number is the step's position, which is also what
 * a branch row's "→ 4" refers to.
 */
export function outline(def: WorkflowDefinition | null | undefined): OutlineSection[] {
  const steps = (Array.isArray(def?.steps) ? (def?.steps as WorkflowStep[]) : [])
    .filter((s) => s && typeof s.id === 'string' && s.id);
  const sections: OutlineSection[] = [];
  steps.forEach((step, i) => {
    const phase = text(step.phase).trim() || null;
    let section = sections[sections.length - 1];
    if (!section || section.phase !== phase) {
      section = { phase, rows: [] };
      sections.push(section);
    }
    section.rows.push({
      n: i + 1,
      id: step.id,
      title: stepLabel(step),
      summary: rowSummary(step, steps),
    });
  });
  return sections;
}
