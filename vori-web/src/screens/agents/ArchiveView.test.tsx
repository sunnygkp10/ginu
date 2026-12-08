/**
 * remote-state-transport design §6.3/§12 L2: `archived_list` used to be
 * fetched whole on every mount of the Archive tab — every closed run,
 * unpaginated, which is what turned it into a 1.88 MB `ack` once the
 * registry grew wide enough to wall the phone's whole data channel
 * behind it (§1.3b of that note). It now asks the server for one page
 * at a time, `page` 0-based on the wire.
 */
import { screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { connection } from '../../connection/connection';
import { useWiredStore } from '../../store/wired';
import { ArchiveView, type ArchivedRecord } from './AgentsScreen';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));

const rec = (label: string, spawned_at: number): ArchivedRecord => ({
  label, title: `Run ${label}`, role: 'worker', status: 'finished',
  spawned_at, run_id: `${label}@${spawned_at}`,
});

beforeEach(() => {
  vi.mocked(connection.act).mockReset();
  useWiredStore.getState().setFromHello({}, ['archived_list']);
});

function renderArchive(url = '/agents?tab=archive') {
  return render(
    <MemoryRouter initialEntries={[url]}>
      <ArchiveView />
    </MemoryRouter>,
  );
}

test('the Archive tab requests one page, not the whole archive', async () => {
  vi.mocked(connection.act).mockImplementation((name, _params, cb) => {
    if (name === 'archived_list') {
      cb?.(true, '', { rows: [rec('a', 3), rec('b', 2)], page: 0, size: 20, total: 2 });
    }
    return '';
  });
  renderArchive();
  await screen.findByText('Run a');
  expect(connection.act).toHaveBeenCalledWith(
    'archived_list', { page: 0, size: 20 }, expect.any(Function),
  );
});

test('paging forward asks the server for the next page, not a client-side slice', async () => {
  vi.mocked(connection.act).mockImplementation((name, params, cb) => {
    if (name !== 'archived_list') return '';
    const p = params as { page?: number };
    if (p.page === 0) cb?.(true, '', { rows: [rec('a', 3)], page: 0, size: 20, total: 21 });
    else cb?.(true, '', { rows: [rec('z', 1)], page: 1, size: 20, total: 21 });
    return '';
  });
  renderArchive('/agents?tab=archive&page=2');
  await screen.findByText('Run z');
  expect(connection.act).toHaveBeenCalledWith(
    'archived_list', { page: 1, size: 20 }, expect.any(Function),
  );
  expect(screen.queryByText('Run a')).not.toBeInTheDocument();
});

test('a page beyond the server total corrects to the real last page instead of showing empty forever', async () => {
  vi.mocked(connection.act).mockImplementation((name, params, cb) => {
    if (name !== 'archived_list') return '';
    const p = params as { page?: number };
    // only page 0 exists; anything else comes back empty with total: 1
    if (p.page === 0) cb?.(true, '', { rows: [rec('a', 3)], page: 0, size: 20, total: 1 });
    else cb?.(true, '', { rows: [], page: p.page, size: 20, total: 1 });
    return '';
  });
  renderArchive('/agents?tab=archive&page=9');
  await screen.findByText('Run a');
});
