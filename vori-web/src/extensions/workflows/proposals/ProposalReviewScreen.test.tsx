/**
 * A2: the review page is read-only — no on/off switch, no Run — carries the
 * hash on Accept, shows "review it again" when the hash is stale, and sends
 * the optional reason on Reject.
 */
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../../testUtils';
import { useLive } from '../../../store/live';
import { useWiredStore } from '../../../store/wired';
import { queryClient } from '../../../connection/query';

const mockQuery = vi.fn();
const mockAct = vi.fn();
vi.mock('../../../connection/connection', () => ({
  QueryError: class extends Error { constructor(public code: string, m: string) { super(m); } },
  connection: { query: (...a: unknown[]) => mockQuery(...a), act: (...a: unknown[]) => mockAct(...a) },
}));

const { ProposalReviewScreen, usesLine } = await import('./ProposalReviewScreen');

const NOW = Math.floor(Date.now() / 1000);
const proposal = (o: Record<string, unknown> = {}) => ({
  slug: 'design-build', name: 'Design build', task: 'dswf', by: 'lane:dswf',
  proposed_at: NOW - 7200, updated_at: NOW - 7200, steps: 2, warnings: [], problems: [],
  hash: 'h1', uses: { agent: ['standard', 'verify'], project: ['attention-panel'] },
  definition: {
    name: 'Design build', steps: [
      { id: 'a', kind: 'agent', agent: 'standard', prompt: 'build it', next: 'b' },
      { id: 'b', kind: 'stop', status: 'done' },
    ],
  },
  ...o,
});

function mount() {
  return render(
    <MemoryRouter initialEntries={['/extensions/workflows/proposals/design-build']}>
      <Routes>
        <Route path="/extensions/workflows/proposals/:slug" element={<ProposalReviewScreen />} />
        <Route path="/extensions/workflows/:slug" element={<div>workflow page</div>} />
        <Route path="/extensions/workflows" element={<div>workflow list</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  queryClient.clear();
  useLive.getState().setConn('live');
  useWiredStore.getState().setFromHello({ extensions: 1 }, [], [], undefined, ['ext.workflow_proposal']);
  mockQuery.mockReset().mockResolvedValue(proposal());
  mockAct.mockReset().mockImplementation(
    (_n: string, _p: unknown, cb: (ok: boolean, why: string, data?: unknown) => void) => cb(true, ''));
});

describe('ProposalReviewScreen', () => {
  test('banner, Uses, and nothing that can switch on or run', async () => {
    mount();
    expect(await screen.findByText(/Nothing here can run yet/)).toBeInTheDocument();
    expect(screen.getByText(/Accepting adds it to your workflows, switched off/)).toBeInTheDocument();
    expect(screen.getByText(/Uses: agents standard, verify · project attention-panel/)).toBeInTheDocument();
    expect(screen.queryByRole('switch')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^run/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  });

  test('Accept carries the hash and lands on the new workflow', async () => {
    mount();
    await userEvent.click(await screen.findByRole('button', { name: 'Accept' }));
    expect(mockAct).toHaveBeenCalledWith(
      'workflow_verb', expect.objectContaining({ action: 'proposal-accept', slug: 'design-build', hash: 'h1' }),
      expect.any(Function));
    expect(await screen.findByText('workflow page')).toBeInTheDocument();
  });

  test('a stale hash shows "review it again", stays on the page and reloads', async () => {
    mockAct.mockImplementation(
      (_n: string, _p: unknown, cb: (ok: boolean, why: string) => void) =>
        cb(false, 'this proposal changed, review it again'));
    mount();
    await userEvent.click(await screen.findByRole('button', { name: 'Accept' }));
    expect(await screen.findByText('this proposal changed, review it again')).toBeInTheDocument();
    expect(screen.queryByText('workflow page')).not.toBeInTheDocument();
    await vi.waitFor(() => expect(mockQuery.mock.calls.length).toBeGreaterThan(1));
  });

  test('Accept is disabled while the proposal has problems', async () => {
    mockQuery.mockResolvedValue(proposal({ problems: ['agent "verify" no longer exists'] }));
    mount();
    expect(await screen.findByText('agent "verify" no longer exists')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Accept' })).toBeDisabled();
  });

  test('Reject sends the optional reason and returns to the list', async () => {
    mount();
    await userEvent.click(await screen.findByRole('button', { name: 'Reject' }));
    await userEvent.type(await screen.findByLabelText(/Reason/), 'too broad');
    const buttons = screen.getAllByRole('button', { name: 'Reject' });
    await userEvent.click(buttons[buttons.length - 1]);
    expect(mockAct).toHaveBeenCalledWith(
      'workflow_verb', expect.objectContaining({ action: 'proposal-reject', slug: 'design-build', reason: 'too broad' }),
      expect.any(Function));
    expect(await screen.findByText('workflow list')).toBeInTheDocument();
  });

  test('a proposal that is gone says so', async () => {
    mockQuery.mockRejectedValue(new Error('no proposal'));
    mount();
    expect(await screen.findByText(/this proposal is gone/)).toBeInTheDocument();
  });
});

describe('usesLine', () => {
  test('lists every kind, pluralised, skipping empty ones', () => {
    expect(usesLine({ agent: ['a', 'b'], skill: [], project: ['p'] })).toBe('agents a, b · project p');
    expect(usesLine(undefined)).toBe('');
  });
});
