/**
 * The budget-visibility strip (vocabui, task 50), driven without a
 * backend — same pattern `RunHistory.test.tsx` uses: the wired registry
 * set directly, `connection.query`/`connection.command` mocked. Covers
 * the two facts task 50 exists to guarantee: a silent budget never
 * happens (an unregistered query renders nothing, not a guess), and the
 * excluded/raise-priority state actually calls the real command.
 */
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import type { VocabularyEntryRow } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { queryClient } from '../../connection/query';
import { useLive } from '../../store/live';
import { useWiredStore } from '../../store/wired';

const mockQuery = vi.fn();
const mockCommand = vi.fn();

vi.mock('../../connection/connection', () => ({
  connection: {
    query: (...args: unknown[]) => mockQuery(...args),
    command: (...args: unknown[]) => mockCommand(...args),
  },
}));

const { BudgetStrip } = await import('./BudgetStrip');

function entry(overrides: Partial<VocabularyEntryRow>): VocabularyEntryRow {
  return {
    kind: 'vocab', slug: 'ginu', name: 'ginu', use_when: '', enabled: true,
    products: [], system: false, source: null, modified: null,
    update_available: false, auto_update: 'inherit', updated_at: 0,
    written: 'ginu', spoken: 'jee-noo', hear: [], bias: 1, priority: 5,
    note: '', warnings: [],
    ...overrides,
  };
}

const ENTRIES = [
  entry({ slug: 'ginu', written: 'ginu', priority: 5 }),
  entry({ slug: 'gizmo', written: 'gizmo', priority: 8 }),
];

const EFFECTIVE = {
  prompt: 'ginu', budget_chars: 600, used_chars: 431,
  included: ['ginu'], dropped: ['gizmo'],
};

beforeEach(() => {
  queryClient.clear();
  mockQuery.mockReset();
  mockCommand.mockReset();
  useLive.getState().setConn('live');
});

describe('BudgetStrip', () => {
  test('renders nothing when ext.vocab_effective is not wired (old backend)', () => {
    useWiredStore.getState().setFromHello({}, [], [], undefined, []);
    const { container } = render(<BudgetStrip entries={ENTRIES} />);
    expect(container).toBeEmptyDOMElement();
    expect(mockQuery).not.toHaveBeenCalled();
  });

  test('renders the budget line and the excluded word once the query resolves', async () => {
    useWiredStore.getState().setFromHello({}, [], [], undefined, ['ext.vocab_effective']);
    mockQuery.mockResolvedValue(EFFECTIVE);
    render(<BudgetStrip entries={ENTRIES} />);
    expect(await screen.findByText(/1 of 2 words are in the transcriber prompt/)).toBeInTheDocument();
    expect(screen.getByText('gizmo')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'raise its priority to include it' })).toBeEnabled();
  });

  test('the raise-priority action calls ext.vocab_edit with a lower priority number', async () => {
    useWiredStore.getState().setFromHello({}, [], [], undefined, ['ext.vocab_effective']);
    mockQuery.mockResolvedValue(EFFECTIVE);
    mockCommand.mockImplementation((_name, _params, cb) => cb(true, ''));
    render(<BudgetStrip entries={ENTRIES} />);
    const button = await screen.findByRole('button', { name: 'raise its priority to include it' });
    fireEvent.click(button);
    await waitFor(() => expect(mockCommand).toHaveBeenCalledWith(
      'ext.vocab_edit', { slug: 'gizmo', patch: { priority: 7 } }, expect.any(Function),
    ));
  });
});
