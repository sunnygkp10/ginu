/**
 * The terminal's own loader states (design §3.2, §1.6): a first fetch
 * covers the terminal, a catch-up wears a thin bar over held lines, a
 * failure offers Retry, and a truncated snapshot offers earlier lines —
 * each control reaching the hook.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import type { AgentRecord } from 'vori-types';
import type { AgentTerm } from '../../store/useAgentTerm';

let term: AgentTerm;
vi.mock('../../store/useAgentTerm', () => ({ useAgentTerm: () => term }));
vi.mock('../../terminal/Term', () => ({ Term: () => <div data-testid="term" /> }));
vi.mock('../../terminal/AgentInput', () => ({ AgentInput: () => null }));
vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));

const { AgentPanel } = await import('./AgentPanel');

const refresh = vi.fn();
const loadEarlier = vi.fn();
const base = (): AgentTerm => ({
  lines: ['x'], offset: 0, epoch: 0, loading: false, updating: false, truncated: false,
  error: null, fallback: false, refresh, loadEarlier,
});
const rec = { label: 'a', status: 'running', tail: [] } as unknown as AgentRecord;

beforeEach(() => { refresh.mockReset(); loadEarlier.mockReset(); term = base(); });

describe('AgentPanel terminal states', () => {
  test('first fetch: a loader over the terminal, no bar', () => {
    term = { ...base(), lines: [], loading: true };
    render(<AgentPanel rec={rec} />);
    expect(screen.getByRole('status', { name: 'Loading terminal' })).toBeTruthy();
    expect(screen.queryByTestId('updating-bar')).toBeNull();
  });

  test('catching up with lines held: the thin bar, no cover', () => {
    term = { ...base(), updating: true };
    render(<AgentPanel rec={rec} />);
    expect(screen.getByTestId('updating-bar')).toBeTruthy();
    expect(screen.queryByRole('status', { name: 'Loading terminal' })).toBeNull();
  });

  test('settled: neither', () => {
    render(<AgentPanel rec={rec} />);
    expect(screen.queryByRole('status')).toBeNull();
  });

  test('a failure says so and Retry reaches the hook', () => {
    term = { ...base(), error: 'timeout' };
    render(<AgentPanel rec={rec} />);
    fireEvent.click(screen.getByText('Retry'));
    expect(refresh).toHaveBeenCalledOnce();
  });

  test('a truncated snapshot offers earlier lines, disabled while one is loading', () => {
    term = { ...base(), truncated: true };
    const { rerender } = render(<AgentPanel rec={rec} />);
    fireEvent.click(screen.getByText('Load earlier lines'));
    expect(loadEarlier).toHaveBeenCalledOnce();
    term = { ...base(), truncated: true, updating: true };
    rerender(<AgentPanel rec={rec} />);
    expect((screen.getByText('Load earlier lines') as HTMLButtonElement).disabled).toBe(true);
  });

  test('a complete snapshot offers no earlier lines', () => {
    render(<AgentPanel rec={rec} />);
    expect(screen.queryByText('Load earlier lines')).toBeNull();
  });
});
