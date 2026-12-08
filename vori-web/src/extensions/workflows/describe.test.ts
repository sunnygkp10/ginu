import { describe, expect, test } from 'vitest';
import { describeStep, ifItFails, outline, whatItDoes } from './describe';
import type { WorkflowDefinition, WorkflowStep } from './graph';
import CATALOGUE_REBUILD from './sampleDefinitions/catalogue-rebuild.json';
import DESIGN_BUILD from './sampleDefinitions/design-build.json';

const attention = CATALOGUE_REBUILD as unknown as WorkflowDefinition;
const design = DESIGN_BUILD as unknown as WorkflowDefinition;

const SCOPE: WorkflowStep[] = [
  { id: 'a', kind: 'notify', message: 'x' },
  { id: 'b', kind: 'notify', title: 'Tell you and stop', message: 'y' },
];

describe('whatItDoes — one sentence per kind', () => {
  test('agent, worker with a project', () => {
    expect(whatItDoes({ id: 's', kind: 'agent', agent: 'verify', project: 'catalogue-panel-site' }))
      .toBe('Sends the verify agent this brief, in the catalogue-panel-site repo.');
  });
  test('agent, inline', () => {
    expect(whatItDoes({ id: 's', kind: 'agent', agent: 'analyst', mode: 'inline' }))
      .toBe('Sends the analyst agent this brief, with no tools, inline.');
  });
  test('agent with no project and no agent still reads', () => {
    expect(whatItDoes({ id: 's', kind: 'agent' })).toBe('Sends an agent this brief, with a worker.');
  });
  test('skill', () => {
    expect(whatItDoes({ id: 's', kind: 'skill', skill: 'summarise' }))
      .toBe('Runs the summarise skill with a worker.');
  });
  test('branch names every case and the otherwise', () => {
    const step: WorkflowStep = {
      id: 'g', kind: 'branch',
      cases: [{ when: { left: '{{steps.v.json.pass}}', op: 'is', right: 'yes' }, next: 'a' }],
      else: 'b',
    };
    expect(whatItDoes(step, SCOPE)).toBe(
      'Chooses: if {{steps.v.json.pass}} is yes → x (step 1); otherwise → Tell you and stop (step 2).');
  });
  test('loop, sequential and parallel', () => {
    const base = { id: 'l', kind: 'loop', over: '{{steps.list.json.items}}', body: [{ id: 'x', kind: 'notify' }, { id: 'y', kind: 'notify' }] };
    expect(whatItDoes(base)).toBe('Repeats its 2 inner steps for each item of list.items, one at a time.');
    expect(whatItDoes({ ...base, mode: 'parallel', parallel_max: 3 }))
      .toBe('Repeats its 2 inner steps for each item of list.items, up to 3 at once.');
  });
  test('checkpoint with options', () => {
    expect(whatItDoes({ id: 'c', kind: 'checkpoint', ask: 'Ship it?', options: ['yes', 'no'] }))
      .toBe('Stops and asks you: “Ship it?”, offering yes, no.');
  });
  test('call names the integration check', () => {
    expect(whatItDoes({ id: 'c', kind: 'call', integration: 'github', run: 'gh pr list' }))
      .toBe('Runs the command `gh pr list` (checks the github integration first).');
  });
  test('subflow', () => {
    expect(whatItDoes({ id: 's', kind: 'subflow', workflow: 'cut-a-release' }))
      .toBe('Runs the workflow cut-a-release and waits for it.');
  });
  test('notify', () => {
    expect(whatItDoes({ id: 'n', kind: 'notify', message: 'Done.' })).toBe('Tells you: “Done.”');
  });
  test('wait for a duration, and until a trigger', () => {
    expect(whatItDoes({ id: 'w', kind: 'wait', for: '10m' })).toBe('Waits 10m.');
    expect(whatItDoes({ id: 'w', kind: 'wait', trigger: 'ci-green' })).toBe('Waits until ci-green fires.');
  });
  test('stop', () => {
    expect(whatItDoes({ id: 'h', kind: 'stop' })).toBe('Ends the run as done.');
    expect(whatItDoes({ id: 'h', kind: 'stop', status: 'failed' })).toBe('Ends the run as failed.');
  });
  test('an unknown kind from a newer backend still reads', () => {
    expect(whatItDoes({ id: 'z', kind: 'teleport' })).toBe('A teleport step.');
  });
});

describe('ifItFails', () => {
  test('uses the workflow default when the step defers', () => {
    expect(ifItFails({ id: 's', kind: 'agent' }, [], { settings: { on_error: { route: 'notify-and-stop' } } }))
      .toBe('No retries. Tells you and stops the run.');
  });
  test('retries, continue and step hand-off', () => {
    expect(ifItFails({ id: 's', kind: 'agent', retry: { attempts: 3 }, on_error: 'continue' }))
      .toBe('Tries up to 3 times. Carries on to the next step.');
    expect(ifItFails({ id: 's', kind: 'agent', on_error: { route: 'step', step: 'b' } }, SCOPE))
      .toBe('No retries. Goes to Tell you and stop (step 2).');
  });
});

describe('describeStep on the catalogue-rebuild definition', () => {
  const verify = attention.steps!.find((s) => s.id === 'v_p01')!;
  const d = describeStep(verify, attention);

  test('position, kind and the sentence', () => {
    expect(d.index).toBe(2);
    expect(d.total).toBe(22);
    expect(d.kindLine).toBe('agent · verify');
    expect(d.what.startsWith('Sends the verify agent this brief, in the catalogue-panel-site repo')).toBe(true);
    expect(d.brief).toMatch(/^Verify the catalogue redesign build/);
    expect(d.answer).toMatch(/structured answer/);
  });
  test('"then" names the next step by position', () => {
    expect(d.then).toEqual([{ kind: 'next', label: 'Then', to: 'g_p01', target: 'branch (step 3)' }]);
  });
  test('a branch lists its case and its otherwise', () => {
    const gate = describeStep(attention.steps!.find((s) => s.id === 'g_p01')!, attention);
    expect(gate.then.map((t) => t.label)).toEqual(['If v_p01.pass is yes', 'Otherwise']);
    expect(gate.then.map((t) => t.to)).toEqual(['b_p2', 'fail_p01']);
  });
});

describe('outline', () => {
  test('the catalogue-rebuild definition: 22 numbered rows, branch rows point at numbers', () => {
    const sections = outline(attention);
    expect(sections).toHaveLength(1);
    expect(sections[0].phase).toBeNull();
    const rows = sections[0].rows;
    expect(rows).toHaveLength(22);
    expect(rows.map((r) => r.n)).toEqual(Array.from({ length: 22 }, (_, i) => i + 1));
    expect(rows[0]).toMatchObject({ id: 'b_p01', summary: 'standard agent, in catalogue-panel-site → answer' });
    expect(rows[2]).toMatchObject({ id: 'g_p01', summary: '→ 5, otherwise → 4' });
    expect(rows[21]).toMatchObject({ id: 'halt', summary: 'ends done' });
  });

  test('consecutive steps with the same phase share a section; a new phase starts one', () => {
    const def: WorkflowDefinition = {
      steps: [
        { id: 'a', kind: 'notify', phase: 'Phase 0', next: 'b' },
        { id: 'b', kind: 'notify', phase: 'Phase 0', next: 'c' },
        { id: 'c', kind: 'notify', phase: 'Phase 2', next: 'd' },
        { id: 'd', kind: 'stop' },
      ],
    };
    const sections = outline(def);
    expect(sections.map((s) => [s.phase, s.rows.map((r) => r.id)])).toEqual([
      ['Phase 0', ['a', 'b']], ['Phase 2', ['c']], [null, ['d']],
    ]);
  });

  test('the 89-step definition outlines every step once, in order', () => {
    const rows = outline(design).flatMap((s) => s.rows);
    expect(rows).toHaveLength(89);
    expect(rows.map((r) => r.id)).toEqual(design.steps!.map((s) => s.id));
  });

  test('an empty or missing definition has no sections', () => {
    expect(outline(null)).toEqual([]);
    expect(outline({})).toEqual([]);
  });
});

describe('parallel sentences, over the real three-branch definition', async () => {
  const { default: FAN } = await import('./runs/sampleRuns/fanout-three-run.json');
  const fan = (FAN as unknown as { definition: WorkflowDefinition }).definition;
  const step = (id: string) => (fan.steps as WorkflowStep[]).find((s) => s.id === id) as WorkflowStep;

  test('a fan-out names its branches, where they meet, and what a failure does', () => {
    const [note] = describeStep(step('plan'), fan).notes;
    expect(note).toContain('Then starts 3 branches side by side: Build A (step 2), Build B (step 4), Check C (step 6).');
    expect(note).toContain('They meet at Report (step 7).');
    expect(note).toContain('If one fails, the others finish first');
    expect(note).not.toContain('At most');
  });

  test('cancel_others says the others are stopped; more branches than parallel_max says they queue', () => {
    const cancel = { ...step('plan'), on_branch_error: 'cancel_others' };
    const small = { ...fan, settings: { ...fan.settings, parallel_max: 2 } };
    const [note] = describeStep(cancel, small).notes;
    expect(note).toContain('the others are stopped');
    expect(note).toContain('At most 2 run at once; the rest wait their turn.');
  });

  test('the step every branch reaches is a join, and says so', () => {
    const notes = describeStep(step('join'), fan).notes;
    expect(notes).toEqual([
      'Where 3 side-by-side branches meet. It starts only when every branch has passed; if one failed, the run stops before it.',
    ]);
    expect(describeStep(step('ba'), fan).notes).toEqual([]);
  });

  test('a lock reads as holding the lock and waiting its turn', () => {
    expect(describeStep(step('mb'), fan).notes).toEqual([
      'Holds the merge:fx lock while it runs. If another branch or run has it, this step waits its turn.',
    ]);
  });

  test('fail: true says the branch is marked failed', () => {
    const notes = describeStep({ id: 'x', kind: 'notify', message: 'tests red', fail: true, next: 'join' }, fan).notes;
    expect(notes.join(' ')).toContain('its branch is marked failed, with this step\'s text as the reason');
  });

  test('a fan-out with no common step says they do not meet; a single next is no fan-out', () => {
    const split: WorkflowDefinition = { steps: [
      { id: 'f', kind: 'notify', message: 'x', next: ['a', 'b'] },
      { id: 'a', kind: 'notify', message: 'a' }, { id: 'b', kind: 'notify', message: 'b' },
    ] };
    expect(describeStep(split.steps![0], split).notes[0]).toContain('They do not meet at one step yet.');
    expect(describeStep({ id: 'g', kind: 'notify', message: 'x', next: 'a' }, split).notes).toEqual([]);
  });

  test('the outline says how many a fan-out starts', () => {
    const rows = outline(fan).flatMap((s) => s.rows);
    expect(rows.find((r) => r.id === 'plan')?.summary).toBe('notify, 3 branches at once');
  });
});
