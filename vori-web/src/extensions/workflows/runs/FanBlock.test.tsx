/**
 * The timeline's parallel block over the real three-branch log (P10's
 * fixture): columns at 1024px and wider, collapsible groups below, the lock
 * wait made visible, and a join row that says how many passed.
 */
import { fireEvent, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { WorkflowRunDetail, WorkflowTimelineFan } from 'vori-types';
import { renderWithProviders as render } from '../../../testUtils';
import fan from './sampleRuns/fanout-three-run.json';
import { Timeline } from './Timeline';
import { fanSummary, laneTitle, laneWord } from './timelineModel';

const rows = (fan as unknown as WorkflowRunDetail).timeline;

function failedVariant() {
  return rows.map((r) => {
    if (r.type === 'fan') {
      const lanes = r.lanes.map((l) => l.branch === 'bc'
        ? { ...l, state: 'failed', error: 'Two tests red', rows: l.rows.filter((x) => x.type === 'step').map((x) => ({ ...x, state: 'failed', error: 'Two tests red' })) }
        : l.branch === 'bb' ? { ...l, state: 'waiting-lock', rows: l.rows.slice(0, 2) } : l);
      return { ...r, state: 'failed', passed: ['ba'], failed: ['bc'], lanes };
    }
    if (r.type === 'event' && r.event === 'fan_joined') {
      return { ...r, text: 'Joined: 1 of 3 passed. Stopped here.', failed: ['bc'], passed: ['ba'] };
    }
    return r;
  }) as typeof rows;
}

function wide(on: boolean) {
  vi.stubGlobal('matchMedia', () => ({
    matches: on, addEventListener: () => {}, removeEventListener: () => {},
  }));
}

afterEach(() => vi.unstubAllGlobals());

const draw = (r: typeof rows) => render(<MemoryRouter><Timeline rows={r} now={0} /></MemoryRouter>);

describe('the fan block', () => {
  test('at 1024px and wider every branch is a column, nothing collapsed', () => {
    wide(true);
    draw(rows);
    const block = document.querySelector('[data-fan="plan"]') as HTMLElement;
    expect(block.getAttribute('data-fan-layout')).toBe('columns');
    expect(block.querySelectorAll('[data-lane]').length).toBe(3);
    expect(block.querySelector('[aria-expanded]')).toBeNull();
    expect(within(block).getAllByText('Build A').length).toBe(2); // head + step
    expect(within(block).getAllByText('Merge B').length).toBe(1);
    expect(screen.getByText(/Side by side: 3 branches/)).toBeTruthy();
  });

  test('below 1024px branches stack as collapsible groups, finished ones closed', () => {
    wide(false);
    draw(rows);
    const block = document.querySelector('[data-fan="plan"]') as HTMLElement;
    expect(block.getAttribute('data-fan-layout')).toBe('stacked');
    const toggles = block.querySelectorAll('[aria-expanded]');
    expect(toggles.length).toBe(3);
    expect(block.querySelector('[data-step="ba"]')).toBeNull(); // all three are done: closed
    fireEvent.click(toggles[0]);
    expect(block.querySelector('[data-step="ba"]')).not.toBeNull();
  });

  test('a branch that waited for the lock says so, in its own column', () => {
    wide(true);
    draw(rows);
    const lane = document.querySelector('[data-lane="bb"]') as HTMLElement;
    expect(within(lane).getByText(/Waiting for the merge:fx lock, held by/)).toBeTruthy();
    expect(lane.querySelector('[data-event="lock_taken"]')).not.toBeNull();
  });

  test('a lane held by the lock reads "Waiting for the merge"; a failed one shows its error and an open group', () => {
    wide(false);
    draw(failedVariant());
    const block = document.querySelector('[data-fan="plan"]') as HTMLElement;
    const bb = block.querySelector('[data-lane="bb"]') as HTMLElement;
    expect(within(bb).getAllByText('Waiting for the merge').length).toBeGreaterThan(0);
    const bc = block.querySelector('[data-lane="bc"]') as HTMLElement;
    expect(bc.getAttribute('data-lane-state')).toBe('failed');
    expect(within(bc).getAllByText('Two tests red').length).toBeGreaterThan(0);
  });

  test('the join is its own row after the block, red when a branch failed', () => {
    wide(true);
    draw(failedVariant());
    const join = document.querySelector('[data-event="fan_joined"]') as HTMLElement;
    expect(join.getAttribute('data-join')).toBe('failed');
    expect(join.textContent).toContain('Joined: 1 of 3 passed');
    const block = document.querySelector('[data-fan="plan"]') as HTMLElement;
    expect(block.contains(join)).toBe(false);
    expect(document.querySelector('[data-event="fan_joined"][data-join]')).not.toBeNull();
  });

  test('words: summary, lane title and state', () => {
    const f = rows.find((r) => r.type === 'fan') as WorkflowTimelineFan;
    expect(fanSummary(f)).toBe('3 branches · 3 passed');
    expect(laneTitle(f.lanes[0])).toBe('Build A');
    expect(laneWord('waiting-lock')).toBe('Waiting for the merge');
  });
});
