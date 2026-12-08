/**
 * agentedit/B4: a rejected `review_accept` — the server refusing to commit
 * a raw edit that fails validation (B3) — must leave the review pane open
 * with the reason visible, never half-close it and never touch the file
 * the user was editing. `MonacoPane`/`MarkdownView` are mocked out: both
 * are lazy-loaded and heavy (real Monaco, a markdown renderer), and the
 * only thing under test here is the accept/reject wiring around them.
 */
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { useLive } from '../store/live';
import { useReview } from '../store/slices';
import { useWiredStore } from '../store/wired';

const mockAct = vi.fn();

vi.mock('../connection/connection', () => ({
  connection: {
    act: (...args: unknown[]) => mockAct(...args),
    query: vi.fn(),
  },
}));

vi.mock('../editor/MonacoPane', () => ({
  default: () => <div data-testid="monaco-stub" />,
}));

vi.mock('./MarkdownView', () => ({
  default: ({ text }: { text: string }) => <div data-testid="markdown-stub">{text}</div>,
}));

const { Scratchpad } = await import('./Scratchpad');

function openReview(id: string, path = 'ticket-triage.md') {
  useReview.getState().apply(
    {
      active: {
        id, agent: `vori:extensions/agents/${path}`, base_version: 'vault',
        files: [path], selection: {}, rewritten: [],
      },
      lease_paths: [path], pending: [],
    },
    1,
  );
}

beforeEach(() => {
  useLive.getState().setConn('live');
  useWiredStore.getState().setFromHello(
    {}, ['review_file', 'review_accept', 'review_abandon', 'review_select', 'review_defer'],
    [], undefined, [],
  );
  mockAct.mockReset().mockImplementation(
    (act: string, _p: unknown, cb?: (ok: boolean, why: string, data?: unknown) => void) => {
      if (act === 'review_file') {
        cb?.(true, '', { path: 'ticket-triage.md', kind: 'document', text: 'You triage tickets.' });
      }
    },
  );
  openReview('rev_1');
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('ReviewPane accept/reject (agentedit/B4)', () => {
  test('a rejected accept shows the reason and keeps the review mounted', async () => {
    render(<Scratchpad occupant={{ kind: 'review' }} onClose={() => {}} />);
    await screen.findByTestId('markdown-stub');

    mockAct.mockImplementation(
      (act: string, _p: unknown, cb?: (ok: boolean, why: string) => void) => {
        if (act === 'review_accept') {
          cb?.(false, "tier: 'apex' is not a field a definition can name");
        }
      },
    );
    fireEvent.click(screen.getByText('Accept'));

    await screen.findByRole('alert');
    expect(screen.getByRole('alert').textContent)
      .toContain("tier: 'apex' is not a field a definition can name");
    // the pane itself is still here — a rejection never closed it
    expect(screen.getByTestId('markdown-stub')).toBeInTheDocument();
    expect(screen.getByText('Accept')).toBeInTheDocument();
  });

  test('a successful accept clears any prior rejection reason', async () => {
    render(<Scratchpad occupant={{ kind: 'review' }} onClose={() => {}} />);
    await screen.findByTestId('markdown-stub');

    mockAct.mockImplementation(
      (act: string, _p: unknown, cb?: (ok: boolean, why: string) => void) => {
        if (act === 'review_accept') cb?.(false, 'first attempt: refused');
      },
    );
    fireEvent.click(screen.getByText('Accept'));
    await screen.findByRole('alert');

    mockAct.mockImplementation(
      (act: string, _p: unknown, cb?: (ok: boolean, why: string) => void) => {
        if (act === 'review_accept') cb?.(true, '');
      },
    );
    fireEvent.click(screen.getByText('Accept'));
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
  });

  test('a fresh review taking over the pane drops the stale reason', async () => {
    render(<Scratchpad occupant={{ kind: 'review' }} onClose={() => {}} />);
    await screen.findByTestId('markdown-stub');

    mockAct.mockImplementation(
      (act: string, _p: unknown, cb?: (ok: boolean, why: string) => void) => {
        if (act === 'review_accept') cb?.(false, 'refused — fix and retry');
      },
    );
    fireEvent.click(screen.getByText('Accept'));
    await screen.findByRole('alert');

    act(() => openReview('rev_2', 'other-agent.md'));
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
  });
});
