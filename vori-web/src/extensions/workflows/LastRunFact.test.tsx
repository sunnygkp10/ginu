/**
 * The card's "last run" fact. A workflow run log stamps `ts` as epoch
 * SECONDS (`time.time()`), where trigger runs stamp an ISO string; reading
 * the number as milliseconds put every workflow's last run 1970.
 */
import { render } from '@testing-library/react';
import { describe, expect, test, vi } from 'vitest';
import { stampMs } from '../../app/format';

const mockUseServerQuery = vi.fn();
vi.mock('../../connection/query', () => ({
  useServerQuery: (...a: unknown[]) => mockUseServerQuery(...a),
}));

const { LastRunFact } = await import('./LastRunFact');

function withRuns(runs: unknown[]) {
  mockUseServerQuery.mockReturnValue({ isSuccess: true, data: { runs } });
  const { container } = render(<LastRunFact slug="wf" />);
  return container.textContent ?? '';
}

describe('LastRunFact', () => {
  test('an epoch-seconds start reads as a recent relative time, not 1970', () => {
    const startedAt = Date.now() / 1000 - 2 * 3600;
    const text = withRuns([{ started_at: startedAt, terminal: 'done', finished: true }]);
    expect(text).toContain('2h ago');
    expect(text).not.toContain('1970');
  });

  test('an ISO start still reads as before', () => {
    const iso = new Date(Date.now() - 3 * 3600 * 1000).toISOString();
    expect(withRuns([{ started_at: iso, terminal: 'failed', finished: true }])).toContain('3h ago');
  });

  test('a never-run workflow says so', () => {
    expect(withRuns([])).toBe('never run');
  });

  test('a zero or missing stamp shows no date at all', () => {
    expect(withRuns([{ started_at: 0, terminal: 'done', finished: true }])).not.toContain('1970');
    expect(stampMs(0)).toBeNull();
    expect(stampMs(undefined)).toBeNull();
  });
});
