/**
 * T18: a permission ask raised from VS Code (a tab, a sub-agent in it, or
 * a lane it spawned) is read-only in the app until the engine sets
 * `fallback`; the grants list says where each grant was made.
 */
import { beforeEach, expect, test, vi } from 'vitest';
import { screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import type { PermissionAsk } from 'vori-types';
import { renderWithProviders as render } from '../testUtils';
import { useAgents, useAttention, useExtActivity, usePermissions } from '../store/slices';
import { useStage } from './stage';
import { AttentionPanel } from './AttentionPanel';
import { PermissionCard } from '../components/AttentionCard';

vi.mock('../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));

const ask = (over: Partial<PermissionAsk> = {}): PermissionAsk => ({
  agent: 'vscode-site-1', action_class: 'commit', obj: 'commit to main', irreversible: false,
  asked_at: 100, tool_input: {}, tool: 'Bash', can_always: false, ...over,
});

function seed(asks: PermissionAsk[]) {
  usePermissions.getState().apply({ pending: asks, standing_grants: [], server_grants: [], tool_grants: [], mode: '' }, 1);
  useAttention.getState().apply({
    queue: [], awaiting_answer: false, pending_consent: {},
    pacing: { gap_s: 0, nudge_gap_s: 0, unanswered: 0, muted: false, silent_until: 0 },
  }, 1);
  useExtActivity.getState().apply({ triggers: [], runs: [], awaiting: {}, pending_install: {}, probing: [], hooks_wired: false }, 1);
  useAgents.getState().apply({ agents: {}, scratchpad: {} }, 1);
  useStage.getState().openPanel(false);
}
beforeEach(() => vi.clearAllMocks());

test('an IDE-origin ask in the panel has no buttons until the fallback flag is set', () => {
  seed([ask({ origin: 'ide:vscode-site-1', fallback: false })]);
  const { unmount } = render(<MemoryRouter><AttentionPanel /></MemoryRouter>);
  expect(screen.getByText('waiting in VS Code')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /approve/i })).toBeNull();
  expect(screen.queryByRole('button', { name: /deny/i })).toBeNull();
  unmount();
  seed([ask({ origin: 'ide:vscode-site-1', fallback: true })]);
  render(<MemoryRouter><AttentionPanel /></MemoryRouter>);
  expect(screen.getByRole('button', { name: /approve/i })).toBeInTheDocument();
  expect(screen.queryByText('waiting in VS Code')).toBeNull();
});

test('an ask with no origin keeps its buttons', () => {
  seed([ask()]);
  render(<MemoryRouter><AttentionPanel /></MemoryRouter>);
  expect(screen.getByRole('button', { name: /approve/i })).toBeInTheDocument();
});

test('a sub-agent ask shows its label', () => {
  seed([ask({ origin: 'ide:vscode-site-1', fallback: false, subagent: 'tests-writer' })]);
  render(<MemoryRouter><AttentionPanel /></MemoryRouter>);
  expect(screen.getByText(/sub-agent tests-writer/)).toBeInTheDocument();
});

test('the Home permission card is read-only while waiting in VS Code', () => {
  render(<PermissionCard ask={ask({ origin: 'ide:vscode-site-1', fallback: false })} />);
  expect(screen.getByText('waiting in VS Code')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /approve/i })).toBeNull();
});
