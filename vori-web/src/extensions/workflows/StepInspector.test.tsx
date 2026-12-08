import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, test, vi } from 'vitest';
import { StepInspector } from './StepInspector';
import { workflowFacts } from './workflowFacts';
import type { WorkflowDefinition } from './graph';
import CATALOGUE_REBUILD from './sampleDefinitions/catalogue-rebuild.json';
import type { WorkflowAreaRows } from './types';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn() } }));

const rows: WorkflowAreaRows = {
  agents: [], skills: [], integrations: [], surfaces: [], workflows: [], triggers: [],
};

const attention = CATALOGUE_REBUILD as unknown as WorkflowDefinition;

const phased: WorkflowDefinition = {
  slug: 'wf', name: 'WF', description: 'Five build phases, each verified.',
  start: 'a', steps: [
    { id: 'a', kind: 'agent', agent: 'standard', project: 'repo', phase: 'Phase 0', next: 'b' },
    { id: 'b', kind: 'agent', agent: 'verify', phase: 'Phase 0', next: 'c' },
    { id: 'c', kind: 'notify', message: 'hi', phase: 'Phase 2' },
  ],
};

const panel = (def: WorkflowDefinition, onSelect = vi.fn()) => render(
  <StepInspector
    def={def} slug="wf" step={null} selected={null} problems={[]} generalProblems={[]}
    rows={rows} onStepAdded={() => {}} onStepDeleted={() => {}} onSelect={onSelect} onBack={() => {}}
  />);

describe('side panel, nothing selected', () => {
  test('reads first: what it does, the three facts, then the numbered outline by phase', () => {
    panel(phased);
    expect(screen.getByText('What this workflow does')).toBeTruthy();
    expect(screen.getByText('Five build phases, each verified.')).toBeTruthy();
    expect(screen.getByText('Starts')).toBeTruthy();
    expect(screen.getByText('a second run is refused')).toBeTruthy();
    const steps = screen.getByRole('region', { name: 'steps' });
    expect(within(steps).getByText('Phase 0')).toBeTruthy();
    expect(within(steps).getByText('Phase 2')).toBeTruthy();
    expect(within(steps).getAllByRole('button').map((b) => b.textContent?.slice(0, 1))).toEqual(['1', '2', '3']);
  });
  test('an outline row selects that step on the canvas', () => {
    const onSelect = vi.fn();
    panel(phased, onSelect);
    fireEvent.click(within(screen.getByRole('region', { name: 'steps' })).getAllByRole('button')[1]);
    expect(onSelect).toHaveBeenCalledWith('b');
  });
  test('Data and Settings start collapsed when empty, with a count; nothing editable shows', () => {
    panel(phased);
    const data = screen.getByRole('button', { name: /Data/ });
    expect(data.getAttribute('aria-expanded')).toBe('false');
    expect(data.textContent).toContain('none');
    expect(screen.queryByText('new input name')).toBeNull();
    expect(screen.queryByPlaceholderText('new input name')).toBeNull();
  });
  test('Data opens by itself when the workflow has inputs', () => {
    panel({ ...phased, inputs: [{ name: 'repo', required: true }] });
    expect(screen.getByRole('button', { name: /Data/ }).getAttribute('aria-expanded')).toBe('true');
    expect(screen.getByPlaceholderText('new input name')).toBeTruthy();
  });
  test('Data opens on click to the old editors', () => {
    panel(phased);
    fireEvent.click(screen.getByRole('button', { name: /Data/ }));
    expect(screen.getByPlaceholderText('new input name')).toBeTruthy();
  });
  test('adding a step is behind a button, not an always-open form', () => {
    panel(phased);
    expect(screen.queryByText('add a step')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /Add a step/ }));
    expect(screen.getByText('add a step')).toBeTruthy();
  });
  test('the sample catalogue-rebuild definition lists all its steps in order', () => {
    panel(attention);
    const buttons = within(screen.getByRole('region', { name: 'steps' })).getAllByRole('button');
    expect(buttons).toHaveLength(attention.steps!.length);
  });
});

describe('workflowFacts', () => {
  test('the real definition: voice or the button, refused when busy, tells you and stops', () => {
    expect(workflowFacts(attention)).toEqual({
      starts: 'by voice or the Run button · no trigger',
      ifBusy: 'a second run is refused',
      onError: 'tells you and stops',
    });
  });
  test('other settings read in words', () => {
    expect(workflowFacts({ settings: { concurrency: { on_busy: 'queue' }, on_error: { route: 'continue' } } }))
      .toMatchObject({ ifBusy: 'a second run waits its turn', onError: 'carries on' });
  });
});

import { MemoryRouter } from 'react-router-dom';
import type { WorkflowRunDetail } from 'vori-types';
import { lastAttempt } from './lastRun';

const long = 'Verify the catalogue redesign build, phases 0 and 1. '.repeat(6);
const withStep: WorkflowDefinition = {
  slug: 'wf', name: 'WF', start: 'v', steps: [
    { id: 'v', kind: 'agent', agent: 'verify', project: 'repo', prompt: long, phase: 'Phase 0',
      output: { pass: 'boolean' }, next: 'n' },
    { id: 'n', kind: 'notify', message: 'done' },
  ],
} as WorkflowDefinition;

const detail = {
  run_id: 'wf@1', timeline: [
    { type: 'step', step: 'v', title: 'Verify', state: 'failed', verdict: '', error: 'two tests red',
      duration_s: 362, started_at: 1, task: 'wf-v-1', tags: [], attempt: 1 },
    { type: 'step', step: 'v', title: 'Verify', state: 'ok', verdict: 'Pass: all green', error: '',
      duration_s: 362, started_at: 1, task: 'wf-v-2', tags: [], attempt: 2 },
  ],
} as unknown as WorkflowRunDetail;

const selectedPanel = (onSelect = vi.fn(), lastRunDetail: WorkflowRunDetail | null = detail) => render(
  <MemoryRouter>
    <StepInspector
      def={withStep} slug="wf" step={withStep.steps![0]} selected="v" problems={[]} generalProblems={[]}
      rows={rows} lastRunDetail={lastRunDetail ?? undefined} onStepAdded={() => {}} onStepDeleted={() => {}} onSelect={onSelect} onBack={() => {}}
    />
  </MemoryRouter>);

describe('side panel, a step selected', () => {
  test('reads first: position, what it does with a cut brief, then, if it fails, last run', () => {
    selectedPanel();
    expect(screen.getByText('Step 1 of 2 · Phase 0')).toBeTruthy();
    expect(screen.getByText('What it does')).toBeTruthy();
    expect(screen.getByText(/Sends the verify agent this brief, in the repo repo/)).toBeTruthy();
    expect(screen.getByText('show all')).toBeTruthy();
    expect(screen.getByText('Then')).toBeTruthy();
    expect(screen.getByText('If it fails')).toBeTruthy();
    expect(screen.getByText('Last run')).toBeTruthy();
    expect(screen.getByText('Pass')).toBeTruthy();
    expect(screen.getByText('Pass: all green')).toBeTruthy();
    expect(screen.getByText('open task').getAttribute('href')).toContain('wf-v-2');
  });
  test('show all reveals the whole brief', () => {
    selectedPanel();
    expect(screen.queryByText(long.trim())).toBeNull();
    fireEvent.click(screen.getByText('show all'));
    expect(screen.getByText(long.trim())).toBeTruthy();
  });
  test('a Then row selects the step it points at', () => {
    const onSelect = vi.fn();
    selectedPanel(onSelect);
    fireEvent.click(screen.getByText(/notify|Tells you|\(step 2\)/, { selector: 'button' }));
    expect(onSelect).toHaveBeenCalledWith('n');
  });
  test('the fields are folded under Edit this step and open on demand', () => {
    selectedPanel();
    const edit = screen.getByRole('button', { name: /Edit this step/ });
    expect(edit.getAttribute('aria-expanded')).toBe('false');
    expect(screen.queryByText('parameters')).toBeNull();
    fireEvent.click(edit);
    expect(screen.getByText('parameters')).toBeTruthy();
    expect(screen.getByText('title')).toBeTruthy();
    expect(screen.getByText(/delete/)).toBeTruthy();
  });
  test('with no run on record there is no Last run section', () => {
    selectedPanel(vi.fn(), null);
    expect(screen.queryByText('Last run')).toBeNull();
  });
});

test('lastAttempt: the latest attempt of that step, nothing for another step', () => {
  expect(lastAttempt(detail, 'v')?.state).toBe('ok');
  expect(lastAttempt(detail, 'zzz')).toBeNull();
  expect(lastAttempt(undefined, 'v')).toBeNull();
});

describe('side panel, moving between steps', () => {
  const at = (id: string, onSelect = vi.fn(), onBack = vi.fn()) => {
    render(
      <MemoryRouter>
        <StepInspector
          def={phased} slug="wf" step={phased.steps!.find((s) => s.id === id)!} selected={id}
          problems={[]} generalProblems={[]} rows={rows}
          onStepAdded={() => {}} onStepDeleted={() => {}} onSelect={onSelect} onBack={onBack}
        />
      </MemoryRouter>);
    return { onSelect, onBack };
  };
  test('must step to the neighbours along the step order', () => {
    const { onSelect } = at('b');
    fireEvent.click(screen.getByRole('button', { name: 'Next step' }));
    expect(onSelect).toHaveBeenLastCalledWith('c');
    fireEvent.click(screen.getByRole('button', { name: 'Previous step' }));
    expect(onSelect).toHaveBeenLastCalledWith('a');
  });
  test('never offers a previous step before the first or a next one after the last', () => {
    const first = at('a');
    expect((screen.getByRole('button', { name: 'Previous step' }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: 'Previous step' }));
    expect(first.onSelect).not.toHaveBeenCalled();
  });
  test('the last step has a previous but no next', () => {
    at('c');
    expect((screen.getByRole('button', { name: 'Next step' }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole('button', { name: 'Previous step' }) as HTMLButtonElement).disabled).toBe(false);
  });
  test('must go back to the overview', () => {
    const { onBack } = at('b');
    fireEvent.click(screen.getByRole('button', { name: /Overview/ }));
    expect(onBack).toHaveBeenCalledTimes(1);
  });
});
