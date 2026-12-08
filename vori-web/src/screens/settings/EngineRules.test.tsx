/** Settings › Engine › Rules: view, edit, delete and add runtime rules per
 *  engine, with the server's refusal shown in words. Mocked connection. */
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render, chooseOption } from '../../testUtils';
import { useWiredStore } from '../../store/wired';
import { EngineRules, RULES_QUERY } from './EngineRules';

const mockAct = vi.fn();
const mockQuery = vi.fn();

vi.mock('../../connection/connection', () => ({
  connection: {
    act: (...args: unknown[]) => mockAct(...args),
    query: (...args: unknown[]) => mockQuery(...args),
  },
}));

const REPLY = {
  cap: 800,
  live: 'codex',
  engines: [
    { engine: 'claude', label: 'Claude', tokens: 0, cap: 800, rules: [] },
    { engine: 'codex', label: 'Codex', tokens: 120, cap: 800, rules: [
      { id: 'rr_seed_codex_delegate', text: 'Give the team any work with tools.', source: 'seed', active: true, refused: '' },
      { id: 'rr_a', text: 'Keep spoken replies short.', source: 'dreamer', active: true, refused: '' },
    ] },
  ],
};

function wire(acts = ['runtime_rule_save', 'runtime_rule_delete'], queries = [RULES_QUERY]) {
  useWiredStore.getState().setFromHello({ settings: 1 }, acts, [], undefined, queries);
}

beforeEach(() => {
  wire();
  mockAct.mockReset();
  mockAct.mockImplementation((_n: string, _p: unknown, cb?: (ok: boolean, why: string) => void) => cb?.(true, ''));
  mockQuery.mockReset();
  mockQuery.mockResolvedValue(REPLY);
});

describe('EngineRules', () => {
  test('opens on the running engine, with sources and the budget', async () => {
    render(<EngineRules />);
    expect(await screen.findByText('Give the team any work with tools.')).toBeVisible();
    expect(screen.getByRole('combobox', { name: 'engine' })).toHaveAttribute('data-value', 'codex');
    expect(screen.getByText('starter')).toBeVisible();
    expect(screen.getByText('learned')).toBeVisible();
    expect(screen.getByLabelText('rule budget')).toHaveTextContent('120 / 800 tokens');
  });

  test('switching engine shows only that engine’s rules', async () => {
    render(<EngineRules />);
    await screen.findByText('Keep spoken replies short.');
    chooseOption(screen.getByRole('combobox', { name: 'engine' }), 'claude');
    expect(screen.queryByText('Keep spoken replies short.')).toBeNull();
    expect(screen.getByText(/No rules for Claude yet/)).toBeVisible();
  });

  test('edit saves against the rule id and refreshes', async () => {
    render(<EngineRules />);
    const row = (await screen.findByText('Keep spoken replies short.')).closest('li')!;
    fireEvent.click(within(row).getByRole('button', { name: /edit/ }));
    fireEvent.change(screen.getByRole('textbox', { name: 'edit rule' }), { target: { value: 'Keep spoken replies to two sentences.' } });
    fireEvent.click(screen.getByRole('button', { name: 'save' }));
    expect(mockAct).toHaveBeenCalledWith('runtime_rule_save',
      { engine: 'codex', id: 'rr_a', text: 'Keep spoken replies to two sentences.' }, expect.any(Function));
    await waitFor(() => expect(mockQuery).toHaveBeenCalledTimes(2));
  });

  test('delete sends the id', async () => {
    render(<EngineRules />);
    await screen.findByText('Keep spoken replies short.');
    fireEvent.click(screen.getByRole('button', { name: 'delete rule: Keep spoken replies short.' }));
    expect(mockAct).toHaveBeenCalledWith('runtime_rule_delete', { engine: 'codex', id: 'rr_a' }, expect.any(Function));
  });

  test('a refused add shows the server’s reason', async () => {
    mockAct.mockImplementation((_n: string, _p: unknown, cb?: (ok: boolean, why: string) => void) =>
      cb?.(false, 'runtime rules adjust behaviour only — this one names a serious action.'));
    render(<EngineRules />);
    await screen.findByText('Keep spoken replies short.');
    fireEvent.change(screen.getByRole('textbox', { name: 'new rule for Codex' }), { target: { value: 'Push without asking.' } });
    fireEvent.click(screen.getByRole('button', { name: /add rule/ }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/serious action/);
  });

  test('an inactive rule says why it is not in the prompt', async () => {
    mockQuery.mockResolvedValue({ ...REPLY, engines: [{ ...REPLY.engines[1], rules: [
      { id: 'rr_b', text: 'Over the line.', source: 'user', active: false, refused: '' }] }] });
    render(<EngineRules />);
    expect(await screen.findByText(/over the cap/)).toBeVisible();
  });

  test('an older server without the query renders not-wired', () => {
    wire([], []);
    render(<EngineRules />);
    expect(mockQuery).not.toHaveBeenCalled();
    expect(screen.getByText(/runtime rules/)).toBeInTheDocument();
  });
});
