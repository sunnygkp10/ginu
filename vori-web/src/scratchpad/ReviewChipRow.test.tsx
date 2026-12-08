/**
 * reviewstuck: the parked chip's two doors.
 *
 * The user: "currently parked review are showing on scratchpad heading and not
 * going … also a manual remove button". This is the manual half — the × that
 * bins one parked review by hand, without reopening it and without waiting
 * out the day-long TTL.
 *
 * The assertions that matter are as much about refusal as about success:
 *   - the × acts `review_forget` with that chip's own key, and nothing else;
 *   - it is ABSENT, not merely inert, on a backend that never announced the
 *     act (an old server, or a rule that isn't wired yet) — a control that
 *     does nothing when pressed is worse than no control;
 *   - it is fire-and-forget, so a refused or unanswered remove leaves the
 *     chip exactly where it was rather than vanishing optimistically.
 */
import { fireEvent, screen } from '@testing-library/react';
import type { ReviewPendingItem } from 'vori-types';
import { beforeEach, describe, expect, test, vi } from 'vitest';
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

const { ReviewChipRow } = await import('./panel');

/** A parked review, exactly the shape `review_queue.put` writes. */
function parked(
  key: string, display: string, target: ReviewPendingItem['target'],
): ReviewPendingItem {
  return {
    key, kind: 'review-pending', label: key, display,
    target, deferred_at: 1_700_000_000,
  };
}

function publish(items: ReviewPendingItem[]) {
  useReview.getState().apply({ active: {}, lease_paths: [], pending: items }, 1);
}

/** what the server told us it serves; `undefined` = an old server with no
 *  capability list at all, which the client reads as "everything" */
function hello(acts?: string[]) {
  useWiredStore.getState().setFromHello(
    {}, acts, [], undefined, [],
  );
}

beforeEach(() => {
  useLive.getState().setConn('live');
  mockAct.mockReset();
  hello(['review_open', 'stage_review', 'review_forget']);
  publish([parked('auth-refactor', 'auth refactor', { type: 'task', label: 'auth-refactor' })]);
});

describe('the parked chip row (reviewstuck)', () => {
  test('the × removes that chip by key, and does not reopen it', () => {
    render(<ReviewChipRow />);
    fireEvent.click(screen.getByLabelText('remove auth refactor from the scratchpad'));
    expect(mockAct).toHaveBeenCalledWith('review_forget', { key: 'auth-refactor' });
    // binning is not reopening: no door is used on the way past
    expect(mockAct).not.toHaveBeenCalledWith('review_open', expect.anything());
    expect(mockAct).not.toHaveBeenCalledWith('stage_review', expect.anything());
  });

  test('the chip still reopens through the door its target names', () => {
    render(<ReviewChipRow />);
    fireEvent.click(screen.getByText('auth refactor'));
    expect(mockAct).toHaveBeenCalledWith('review_open', { agent: 'auth-refactor' });
  });

  test('a work chip reopens the stage, not the task door', () => {
    publish([parked('vori:projects/demo/review', 'demo review',
      { type: 'work', project: 'demo', stage: 'review' })]);
    render(<ReviewChipRow />);
    fireEvent.click(screen.getByText('demo review'));
    expect(mockAct).toHaveBeenCalledWith('stage_review', { project: 'demo', stage: 'review' });
  });

  test('a work_file chip has no reopen door, and its × is the whole of its use', () => {
    publish([parked('vori:agents/scribe', 'scribe', {
      type: 'work_file', scope: 'agents', name: 'scribe',
    })]);
    render(<ReviewChipRow />);
    fireEvent.click(screen.getByText('scribe'));
    expect(mockAct).not.toHaveBeenCalled();
    fireEvent.click(screen.getByLabelText('remove scribe from the scratchpad'));
    expect(mockAct).toHaveBeenCalledWith('review_forget', { key: 'vori:agents/scribe' });
  });

  test('a backend that does not serve review_forget gets no × at all', () => {
    hello(['review_open', 'stage_review']);
    render(<ReviewChipRow />);
    expect(screen.getByText('auth refactor')).toBeInTheDocument();
    expect(screen.queryByLabelText('remove auth refactor from the scratchpad'))
      .not.toBeInTheDocument();
  });

  test('an old server with no capability list still gets the × ', () => {
    hello(undefined);
    render(<ReviewChipRow />);
    expect(screen.getByLabelText('remove auth refactor from the scratchpad'))
      .toBeInTheDocument();
  });

  test('the row renders nothing when nothing is parked', () => {
    publish([]);
    render(<ReviewChipRow />);
    expect(screen.queryByText('not now')).not.toBeInTheDocument();
  });

  test('a remove that the server never answers leaves the chip standing', () => {
    // fire-and-forget: the chip goes on the next `review_pending_changed`,
    // never on an optimistic write, so a refused remove is not a chip that
    // disappeared and came back
    render(<ReviewChipRow />);
    fireEvent.click(screen.getByLabelText('remove auth refactor from the scratchpad'));
    expect(screen.getByText('auth refactor')).toBeInTheDocument();
  });
});
