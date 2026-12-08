/**
 * A live run reads on the canvas: finished steps with their outcome, the
 * cursor step by the run's status, and a way into each spawned task.
 */
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, test } from 'vitest';
import { WorkflowCanvas } from './WorkflowCanvas';
import { liveStripText, sideBySide, stepRunStates, taskHref } from './format';
import { layoutWorkflow } from './layout';
import type { WorkflowRunActivity } from './types';

const def = {
  slug: 'wf', start: 'a', steps: [
    { id: 'a', kind: 'agent', agent: 'x', prompt: 'p', next: 'b' },
    { id: 'b', kind: 'agent', agent: 'x', prompt: 'p', next: 'c' },
    { id: 'c', kind: 'notify', message: 'hi' },
  ],
} as never;

const run = (over: Partial<WorkflowRunActivity>): WorkflowRunActivity => ({
  run_id: 'wf@1', workflow: 'wf', name: 'wf', status: 'running', by: 'voice', step: 'b',
  step_index: 1, step_count: 3, started_at: 1, updated_at: 1, message: '', error: '',
  armed: [], older_version: false,
  history: [{ step: 'a', status: 'ok' }], task_labels: { a: 'wf-a-1', b: 'wf-b-1' },
  ...over,
});

describe('stepRunStates', () => {
  test('finished steps keep their outcome, the cursor reads the run status', () => {
    const m = stepRunStates(run({}));
    expect(m.get('a')).toEqual({ state: 'done', task: 'wf-a-1' });
    expect(m.get('b')).toEqual({ state: 'running', task: 'wf-b-1' });
    expect(m.has('c')).toBe(false);
  });
  test('a checkpoint run waits on you; a wait step just waits; an error is failed', () => {
    expect(stepRunStates(run({ status: 'checkpoint' })).get('b')?.state).toBe('waiting-on-you');
    expect(stepRunStates(run({ status: 'waiting' })).get('b')?.state).toBe('waiting');
    expect(stepRunStates(run({ history: [{ step: 'a', status: 'error' }] })).get('a')?.state).toBe('failed');
  });
  test('an older backend with no lists still marks the cursor; no run marks nothing', () => {
    expect(stepRunStates(run({ history: undefined, task_labels: undefined })).get('b')?.state).toBe('running');
    expect(stepRunStates(undefined).size).toBe(0);
  });
});

describe('a run with several cursors', () => {
  const three = (over: Partial<WorkflowRunActivity> = {}) => run({
    step: 'a', history: [], task_labels: {},
    steps: [{ step: 'a', branch: 'a' }, { step: 'b', branch: 'b' }, { step: 'c', branch: 'c' }],
    fans: { f: { join: 'j', joined: false, branches: { a: 'running', b: 'waiting-lock', c: 'running' } } },
    ...over,
  });
  test('every cursor is painted; the one held by the lock waits for the merge', () => {
    const m = stepRunStates(three());
    expect(m.get('a')?.state).toBe('running');
    expect(m.get('b')?.state).toBe('waiting-lock');
    expect(m.get('c')?.state).toBe('running');
  });
  test('a checkpoint still outranks running, and an older backend (no steps) keeps one cursor', () => {
    expect(stepRunStates(three({ status: 'checkpoint' })).get('a')?.state).toBe('waiting-on-you');
    expect([...stepRunStates(three({ steps: undefined })).keys()]).toEqual(['a']);
  });
  test('the canvas shows three running nodes and one waiting for the merge', () => {
    const d = { slug: 'wf', start: 'a', steps: [
      { id: 'a', kind: 'notify', message: 'a', next: 'j' }, { id: 'b', kind: 'notify', message: 'b', next: 'j' },
      { id: 'c', kind: 'notify', message: 'c', next: 'j' }, { id: 'j', kind: 'notify', message: 'j' },
    ] } as never;
    const { container } = render(
      <MemoryRouter>
        <WorkflowCanvas layout={layoutWorkflow(d)} selected={null} problemStepIds={new Set()}
          runStates={stepRunStates(three())} onSelect={() => {}} />
      </MemoryRouter>,
    );
    expect(container.querySelectorAll('[data-run-state="running"]')).toHaveLength(2);
    expect(container.querySelectorAll('[data-run-state="waiting-lock"]')).toHaveLength(1);
    expect(screen.getAllByText('waiting')).toHaveLength(1); // the strip carries the long phrase
  });
  test('the list says how many are side by side', () => {
    expect(liveStripText([three()])).toBe('1 running · 3 side by side');
    expect(liveStripText([run({})])).toBe('1 running');
    expect(sideBySide(run({}))).toBe(0);
  });
});

describe('WorkflowCanvas with a live run', () => {
  test('paints states and links each spawned task', () => {
    const layout = layoutWorkflow(def);
    const { container } = render(
      <MemoryRouter>
        <WorkflowCanvas layout={layout} selected={null} problemStepIds={new Set()}
          runStates={stepRunStates(run({}))} onSelect={() => {}} />
      </MemoryRouter>,
    );
    expect(container.querySelector('[data-run-state="done"]')).not.toBeNull();
    expect(container.querySelector('[data-run-state="running"]')).not.toBeNull();
    expect(screen.getAllByText('running now')).toHaveLength(1);
    const links = screen.getAllByText(/open task/);
    expect(links.map((l) => l.closest('a')?.getAttribute('href'))).toEqual(
      [taskHref('wf-a-1'), taskHref('wf-b-1')]);
  });
  test('an idle workflow shows no run state at all', () => {
    const { container } = render(
      <MemoryRouter>
        <WorkflowCanvas layout={layoutWorkflow(def)} selected={null} problemStepIds={new Set()}
          onSelect={() => {}} />
      </MemoryRouter>,
    );
    expect(container.querySelector('[data-run-state]')).toBeNull();
  });
});
