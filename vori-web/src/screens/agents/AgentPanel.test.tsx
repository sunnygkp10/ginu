/**
 * One agent panel, two entry points: the agents screen's card and the
 * scratchpad's "Open agent panel" occupant both render AgentPanel, and both
 * must therefore say which engine/model/role runs the task and how long it
 * has been running. The elapsed clock ticks while the run is live and holds
 * the final duration once it ends; an older backend that lacks `platform`
 * or `terminal_at` degrades to less text, never to a wrong or NaN one.
 */
import { act, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import type { AgentRecord } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { useLive } from '../../store/live';
import { useAgents } from '../../store/slices';
import { useWiredStore } from '../../store/wired';

vi.mock('../../connection/connection', () => ({
  connection: { act: vi.fn(), query: vi.fn() },
}));
vi.mock('../../terminal/Term', () => ({ Term: () => <div data-testid="term" /> }));

const { AgentHeaderLine, runSeconds, engineName } = await import('./AgentPanel');
const { AgentCard } = await import('./AgentsScreen');
const { Scratchpad } = await import('../../scratchpad/Scratchpad');

const NOW = 1_800_000_000;

function rec(o: Partial<AgentRecord> = {}): AgentRecord {
  return {
    label: 'demo', status: 'running', task: '', result: '', tail: [],
    session_id: '', schema_version: 1, pid: 0, base_branch: 'main', base_commit: '',
    branch: '', head_commit: '', dirty_files: 0, commits: 0, harvest_note: '',
    transcript_path: '', worktree_path: '/wt/demo', spawned_at: NOW - 125, updated_at: NOW,
    blocked_since: 0, question: '', dependents: 0, irreversible_pending: false,
    summary: '', tool_uses: 0, model: 'opus', role: 'specialist', narrate: false,
    platform: 'codex',
    ...o,
  };
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(NOW * 1000);
  useLive.setState({ tails: {} });
});
afterEach(() => vi.useRealTimers());

describe('runSeconds / engineName', () => {
  test('live runs count from spawn; finished runs freeze at their end', () => {
    expect(runSeconds(rec(), NOW)).toBe(125);
    expect(runSeconds(rec({ status: 'finished', terminal_at: NOW - 60 }), NOW + 999)).toBe(65);
  });
  test('no start, or no honest end, is no duration', () => {
    expect(runSeconds(rec({ spawned_at: 0 }), NOW)).toBeNull();
    expect(runSeconds(rec({ status: 'finished', terminal_at: 0, done_at: 0, updated_at: 0 }), NOW)).toBeNull();
  });
  test('engine ids get display names; unknown shows as itself; empty is empty', () => {
    expect(engineName('claude')).toBe('Claude');
    expect(engineName('gemini')).toBe('Gemini');
    expect(engineName('newcli')).toBe('newcli');
    expect(engineName(undefined)).toBe('');
  });
});

describe('AgentHeaderLine', () => {
  test('shows engine, model, role and a live clock that ticks', () => {
    render(<AgentHeaderLine rec={rec()} />);
    const line = screen.getByTestId('agent-header-line');
    expect(line.textContent).toContain('Codex');
    expect(line.textContent).toContain('opus');
    expect(line.textContent).toContain('specialist');
    expect(screen.getByTestId('agent-run-time').textContent).toBe('2m 5s');
    act(() => { vi.advanceTimersByTime(3000); });
    expect(screen.getByTestId('agent-run-time').textContent).toBe('2m 8s');
  });
  test('a finished run shows its final duration and stops ticking', () => {
    render(<AgentHeaderLine rec={rec({ status: 'finished', terminal_at: NOW - 5 })} />);
    expect(screen.getByTestId('agent-run-time').textContent).toBe('ran 2m 0s');
    act(() => { vi.advanceTimersByTime(60_000); });
    expect(screen.getByTestId('agent-run-time').textContent).toBe('ran 2m 0s');
  });
  test('an older backend without platform still renders, with no engine word', () => {
    render(<AgentHeaderLine rec={rec({ platform: undefined, model: '' })} />);
    const line = screen.getByTestId('agent-header-line');
    expect(line.textContent).toContain('specialist');
    expect(line.textContent).not.toMatch(/undefined|NaN/);
  });
});

describe('both entry points render the same panel', () => {
  test('the agents screen card carries the header line', () => {
    render(<MemoryRouter><AgentCard rec={rec()} focused={false} /></MemoryRouter>);
    expect(screen.getByTestId('agent-header-line').textContent).toContain('Codex');
    expect(screen.getByTestId('agent-run-time').textContent).toBe('2m 5s');
  });
  test('the scratchpad agent occupant carries the same header line', () => {
    useWiredStore.getState().setFromHello({ acts: ['agent_send'] } as never);
    useAgents.getState().apply({ agents: { demo: rec() }, scratchpad: { agent: 'demo' } }, 1);
    render(<Scratchpad occupant={{ kind: 'agent', label: 'demo' }} onClose={() => {}} />);
    expect(screen.getByTestId('agent-header-line').textContent).toContain('Codex');
    expect(screen.getByTestId('agent-run-time').textContent).toBe('2m 5s');
  });
});
