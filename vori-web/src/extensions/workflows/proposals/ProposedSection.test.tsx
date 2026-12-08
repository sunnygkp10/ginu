/**
 * A1: the "Proposed by agents" section is hidden when empty (and on a
 * backend that does not serve the query), and shows who proposed, how big,
 * and whether it passes every check when there is something to review.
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
vi.mock('../../../connection/connection', () => ({
  QueryError: class extends Error { constructor(public code: string, m: string) { super(m); } },
  connection: { query: (...a: unknown[]) => mockQuery(...a), act: vi.fn() },
}));

const { ProposedSection, checkLine, proposedBy } = await import('./ProposedSection');

const NOW = Math.floor(Date.now() / 1000);
const proposal = (o: Record<string, unknown> = {}) => ({
  slug: 'design-build', name: 'design-build', task: 'dswf', by: 'lane:dswf',
  proposed_at: NOW - 7200, updated_at: NOW - 7200, steps: 78, warnings: [], problems: [],
  hash: 'h1', uses: {}, ...o,
});

function mount() {
  return render(
    <MemoryRouter initialEntries={['/list']}>
      <Routes>
        <Route path="/list" element={<ProposedSection />} />
        <Route path="/extensions/workflows/proposals/:slug" element={<div>review page</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  queryClient.clear();
  useLive.getState().setConn('live');
  useWiredStore.getState().setFromHello({}, [], [], undefined, ['ext.workflow_proposals']);
  mockQuery.mockReset();
});

describe('ProposedSection', () => {
  test('renders nothing when there are no proposals', async () => {
    mockQuery.mockResolvedValue({ proposals: [] });
    const { container } = mount();
    await vi.waitFor(() => expect(mockQuery).toHaveBeenCalled());
    expect(screen.queryByText('Proposed by agents')).not.toBeInTheDocument();
    expect(container).toBeEmptyDOMElement();
  });

  test('renders nothing on a backend that does not serve the query', async () => {
    useWiredStore.getState().setFromHello({}, [], [], undefined, ['ext.runs']);
    mount();
    expect(mockQuery).not.toHaveBeenCalled();
    expect(screen.queryByText('Proposed by agents')).not.toBeInTheDocument();
  });

  test('shows the proposer, size and check, and Review opens the page', async () => {
    mockQuery.mockResolvedValue({ proposals: [proposal()] });
    mount();
    expect(await screen.findByText('Proposed by agents')).toBeInTheDocument();
    expect(screen.getByText('design-build')).toBeInTheDocument();
    expect(screen.getByText(/proposed by task "dswf" · 2h ago/)).toBeInTheDocument();
    expect(screen.getByText(/78 steps · passes every check/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Review' }));
    expect(await screen.findByText('review page')).toBeInTheDocument();
  });
});

describe('check line and proposer', () => {
  test('problems and warnings are never reported as passing', () => {
    expect(checkLine({ problems: ['x'], warnings: [] })).toMatch(/1 problem/);
    expect(checkLine({ problems: [], warnings: ['a', 'b'] })).toBe('2 warnings');
    expect(checkLine({ problems: [], warnings: [] })).toBe('passes every check');
  });
  test('an unnamed proposer reads as an agent', () => {
    expect(proposedBy({ task: '', by: '', proposed_at: 0 })).toBe('proposed by an agent');
  });
});
